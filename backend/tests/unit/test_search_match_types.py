"""普通品类检索允许有证据的关联，严格条件与模型协议仍须逐项核对。"""
import json

import pytest

from app.schemas.search import Requirement, SearchGroup
from app.services.search.evidence import Check, direct_check, evaluate, proof, related_group, related_refs
from app.services.search.plan import literal_groups


def category_group(subject):
    return SearchGroup(id=1, must=[Requirement(id=1, field="category", span=subject)])


def judge(rows, subject="围棋", *, ref=2, decision="pass", relation=None, equivalent=False, strict=False):
    group = category_group(subject)
    check = Check(index=1, group=1, decision=decision, relation=relation,
                  support=[[1, ref]], equivalent=[1] if equivalent else [])
    payload = [{"index": 1, "evidence": dict(enumerate(rows, 1))}]
    enabled = related_group([group], ("只要" if strict else "") + subject)
    return evaluate(json.dumps({"checks": [check.model_dump()], "order": [1]}),
                    payload, [group], False, batch=[83], allow_related=enabled)


@pytest.mark.parametrize("value", ["围棋套装、棋具礼盒", "棋具礼盒、围棋套装"])
def test_complete_set_is_direct_in_either_tag_order(value):
    rows = [[0, "kind", "套装"], [0, "category", value]]
    assert judge(rows).outcomes == {83: "pass"}
    assert judge(rows, equivalent=True).outcomes == {83: "pass"}
    assert direct_check(1, rows, [category_group("围棋")]).decision == "pass"


@pytest.mark.parametrize("value", ["围棋子、棋具", "棋具、围棋子", "折叠棋盘、围棋盘", "围棋盘、折叠棋盘"])
def test_compound_identity_with_evidence_can_be_related_in_either_order(value):
    rows = [[0, "kind", "单品"], [0, "category", value]]
    for kwargs in ({}, {"equivalent": True}, {"decision": "related", "relation": "component"}):
        review = judge(rows, **kwargs)
        assert review.status == "verified" and review.outcomes == {83: "related"}
        assert value in review.reasons[83]
    assert not judge(rows, strict=True).reasons


@pytest.mark.parametrize("subject,name,category", [
    ("围棋棋盘", "棋盘", "折叠棋盘、围棋盘"),
    ("乒乓球球拍", "球拍", "训练用具、乒乓球拍"),
])
def test_repeated_character_at_compound_boundary_needs_independent_product_name(subject, name, category):
    rows = [[0, "kind", "单品"], [0, "category", category]]
    assert not judge(rows, subject, strict=True).reasons
    assert judge([*rows, [0, "name", name]], subject, strict=True).outcomes == {83: "pass"}


def test_no_related_products_for_color_only_attribute_group_negative_or_explicit_scope():
    for query in ("蓝色", "蓝色水杯", "水杯，不要套装", "只要水杯单品", "只看水杯", "含水杯的套装", "水杯或雨伞"):
        groups = literal_groups(query, {"水杯", "雨伞"})
        assert groups and related_group(groups, query) is None
    assert related_group([category_group("水杯")], "水杯相关设计") == 1


def test_related_proof_needs_subject_in_current_product_not_color_description_or_member():
    rows = [[0, "kind", "单品"], [0, "category", "天地盖礼盒、水杯包装盒"], [0, "color", "蓝色"],
            [0, "description", "可在水杯旁展示"], [1, "category", "水杯配件"], [0, "name", "水杯说明卡"]]
    assert related_refs(category_group("水杯").must[0], rows) == [2]
    for ref in (1, 3, 4, 5, 6, 7):
        rejected = judge(rows, "水杯", ref=ref, decision="related", relation="packaging")
        assert not rejected.reasons and rejected.disputed == [83]
    verified = judge(rows, "水杯", decision="related", relation="packaging")
    assert verified.reasons == {83: "专用包装 · 品类「天地盖礼盒、水杯包装盒」"}
    assert not judge(rows, "水杯", decision="related", relation="packaging", strict=True).reasons


def test_set_color_cannot_be_used_for_member_even_on_single_category_set():
    rows = [[0, "kind", "套装"], [0, "category", "水杯套装"], [0, "color", "蓝色"],
            [1, "category", "水杯"], [1, "color", "红色"], [2, "category", "雨伞"], [2, "color", "蓝色"]]
    group, = literal_groups("蓝色水杯", {"水杯"})
    assert not proof(Check(index=1, group=1, decision="pass", support=[[1, 3], [2, 2]]), group, rows)
    for query, expected in (("蓝色水杯", "unknown"), ("蓝色水杯套装", "pass"),
                            ("包含蓝色水杯的套装", "unknown"), ("包含红色水杯的套装", "pass")):
        assert direct_check(1, rows, literal_groups(query, {"水杯"})).decision == expected


@pytest.mark.parametrize("name", ["毛巾架", "毛巾清洗剂", "毛巾包装盒", "毛巾杆", "毛巾标签"])
def test_accessory_cannot_become_an_exact_product_or_trigger_membership(name):
    rows = [[0, "kind", "单品"], [0, "category", "日用品、" + name]]
    assert judge(rows, "毛巾", equivalent=True).outcomes[83] != "pass"
    assert not judge(rows, "毛巾", strict=True, equivalent=True).reasons
