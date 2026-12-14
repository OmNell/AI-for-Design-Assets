"""搜索范围独立于商品名，套装成员的属性归属于同一对象。"""
import pytest

from app.schemas.search import Requirement, SearchGroup
from app.services.search.plan import Plan, build_plan, literal_groups


def rules(group):
    return {(r.target, r.field, r.span) for r in group.must}


@pytest.mark.parametrize("query", ["只要水杯单品", "只看单品水杯", "水杯，只看单品", "找水杯的单品"])
def test_explicit_item_scope_is_not_a_category_suffix(query):
    for parsed in (None, Plan(groups=[SearchGroup(id=1, must=[
        Requirement(id=1, field="category", span="水杯"),
    ])])):
        plan, _ = build_plan(query, parsed, set())
        assert rules(plan.groups[0]) == {("product", "kind", "单品"), ("product", "category", "水杯")}
        assert plan.fields == {"category": ["水杯"]}
        assert plan.edited(["kind"]).effective_query() == "水杯"


def test_attributes_and_negative_scope_cannot_be_dropped_by_model():
    inaccurate = Plan(groups=[SearchGroup(id=1, must=[Requirement(id=1, field="category", span="雨伞")])])
    plan, _ = build_plan("蓝色雨伞，不要套装？", inaccurate, set())
    group, = plan.groups
    assert rules(group) == {("product", "color", "蓝色"), ("product", "category", "雨伞")}
    excluded, = group.exclude
    assert (excluded.target, excluded.field, excluded.span) == ("product", "kind", "套装")
    assert plan.edited(["exclude:套装"]).groups[0].exclude == []


@pytest.mark.parametrize("query", ["包含蓝色的保温壶的套装", "含蓝色保温壶的套装", "找内含蓝色保温壶的套装"])
def test_single_member_scope_binds_attributes_even_when_model_flattens(query):
    flat = Plan(groups=[SearchGroup(id=1, must=[
        Requirement(id=1, field="kind", span="套装"), Requirement(id=2, field="color", span="蓝色"),
        Requirement(id=3, field="category", span="保温壶"),
    ])])
    for parsed in (None, flat):
        plan, _ = build_plan(query, parsed, set())
        assert rules(plan.groups[0]) == {("product", "kind", "套装"), ("member1", "category", "保温壶"),
                                         ("member1", "color", "蓝色")}


def test_explicit_multi_member_plan_and_member_exclusion_are_preserved():
    query = "包含红色笔筒与蓝色笔记本的套装，不要塑料"
    parsed = Plan(groups=[SearchGroup(id=1, must=[
        Requirement(id=1, field="kind", span="套装"),
        Requirement(id=2, target="member1", field="category", span="笔筒"),
        Requirement(id=3, target="member1", field="color", span="红色"),
        Requirement(id=4, target="member2", field="category", span="笔记本"),
        Requirement(id=5, target="member2", field="color", span="蓝色"),
    ], exclude=[Requirement(id=6, target="member1", field="material", span="塑料")])])
    assert not literal_groups(query, set())
    plan, _ = build_plan(query, parsed, set())
    assert plan.groups == parsed.groups


def test_scope_markers_leave_product_identity_and_non_product_topics_intact():
    for query, category in (("围棋相关设计", "围棋"), ("杯垫的相关产品", "杯垫"),
                            ("只要围棋棋盘", "围棋棋盘"), ("围棋套装", "围棋套装"),
                            ("只要单品咖啡", "单品咖啡"), ("水杯包装盒", "水杯包装盒")):
        plan, _ = build_plan(query, None, {"围棋套装", "单品咖啡", "水杯包装盒"})
        assert rules(plan.groups[0]) == {("product", "category", category)}
    topic = Plan(groups=[SearchGroup(id=1, must=[Requirement(id=1, field="festival", span="春节")])])
    plan, _ = build_plan("春节相关设计", topic, set())
    assert plan.groups == topic.groups


def test_related_design_preserves_category_misread_as_material_name():
    mistaken = Plan(groups=[SearchGroup(id=1, must=[
        Requirement(id=1, field="color", span="蓝色"),
        Requirement(id=2, field="material_name", span="手提袋"),
    ])])
    plan, _ = build_plan("蓝色手提袋相关设计", mistaken, set())
    assert rules(plan.groups[0]) == {("product", "color", "蓝色"), ("product", "category", "手提袋")}


def test_repeated_virtual_recall_field_is_not_an_extra_label_or_a_lost_condition():
    data = {"groups": [{"id": 1, "must": [
        {"id": 1, "field": "category", "span": "包装盒"},
        {"id": 2, "field": "compatibility", "span": "水杯"},
    ]}], "fields": {"category": ["包装盒"], "compatibility": ["水杯"]}}
    parsed = Plan.model_validate(data)
    assert parsed.fields == {"category": ["包装盒"]}
    plan, _ = build_plan("给水杯用的包装盒", parsed, set())
    assert {r.field for r in plan.groups[0].must} == {"category", "compatibility"}
    exact, _ = build_plan("水杯包装盒", parsed, {"水杯包装盒"})
    assert rules(exact.groups[0]) == {("product", "category", "水杯包装盒")}
    for invalid in ({"compatibility": ["未提到的对象"]}, {"unknown": ["水杯"]}):
        with pytest.raises(ValueError):
            Plan.model_validate({**data, "fields": invalid})
