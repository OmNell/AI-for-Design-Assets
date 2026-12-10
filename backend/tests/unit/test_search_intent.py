import pytest

from app.schemas.search import Conditions
from app.services.search.intent import interpret


@pytest.mark.parametrize(("query", "category", "attributes"), [
    ("我想找一个蓝色的毛巾", "毛巾", {"color": ["蓝色"]}),
    ("有蓝色的毛巾吗？", "毛巾", {"color": ["蓝色"]}),
    ("请问有没有蓝色毛巾？", "毛巾", {"color": ["蓝色"]}),
    ("搜毛巾", "毛巾", {}),
    ("藏青面巾", "面巾", {"color": ["藏青"]}),
    ("搜蓝色毛巾架", "毛巾架", {"color": ["蓝色"]}),
    ("查找蓝色冰桶", "冰桶", {"color": ["蓝色"]}),
    ("不锈钢的保温杯", "保温杯", {"material": ["不锈钢"]}),
    ("找一款白色的玻璃花瓶", "花瓶", {"color": ["白色"], "material": ["玻璃"]}),
])
def test_explicit_products_during_query_model_outage(query, category, attributes):
    conditions = interpret(query, None)
    assert conditions.fields == {"category": [category], **attributes}
    assert set(conditions.required_fields) == set(conditions.fields)
    assert conditions.keywords == []


@pytest.mark.parametrize("query", ["毛巾，最好是蓝色", "找一条最好是蓝色的毛巾", "毛巾，蓝色优先"])
def test_explicit_product_with_color_preference(query):
    mistaken = Conditions(fields={"category": ["毛巾", "面巾"], "color": ["蓝色"]},
                          required_fields=["category", "color"])
    for parsed in [None, mistaken]:
        conditions = interpret(query, parsed)
        assert conditions.required_fields == ["category"]
        assert conditions.fields["color"] == ["蓝色"]
    assert "面巾" in interpret(query, mistaken).fields["category"]


def test_open_ended_queries_preserve_model_scope_and_keyword_fallback():
    model = Conditions(fields={"usage_scene": ["夏日活动"], "category": ["礼品"]}, required_fields=["category"])
    query = "适合夏日活动的礼品，想找一些灵感"
    conditions = interpret(query, model)
    assert conditions.fields == {"usage_scene": ["夏日活动"]}
    assert conditions.required_fields == []
    assert interpret(query, None).fields == {}
    assert interpret("陶瓷", None).keywords == ["陶瓷"]
    assert interpret("找设计参考", None).required_fields == []
    assert interpret("蓝色调的包装设计灵感", None).required_fields == []
    assert interpret("适合海边活动的蓝色礼品", None).required_fields == []


def test_color_without_a_product_can_span_categories():
    assert interpret("蓝色", None).required_fields == ["color"]
    assert interpret("最好是蓝色", None).required_fields == []


def test_excluded_clause_is_not_a_required_field():
    conditions = interpret("找一个蓝色冰桶，不要塑料", None)
    assert set(conditions.required_fields) == {"category", "color"}
    assert conditions.fields["category"] == ["冰桶"]
    assert conditions.exclude == ["塑料"]


def test_expansions_preserve_precise_color_and_product_head():
    expanded = Conditions(fields={"category": ["毛巾", "纯棉毛巾", "面巾", "毛巾架"],
                                  "color": ["藏青", "蓝色"]})
    result = interpret("藏青毛巾", expanded)
    assert result.fields == {"category": ["毛巾", "纯棉毛巾", "面巾"], "color": ["藏青"]}


def test_literal_parser_preserves_additional_search_terms():
    parsed = Conditions(fields={"category": ["毛巾"], "color": ["蓝色"]}, keywords=["联名", "蓝色"])
    assert interpret("蓝色的联名毛巾", parsed).keywords == ["联名"]
