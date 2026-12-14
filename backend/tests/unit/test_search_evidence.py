"""开放品类核验契约。模型可以决定语义等价，但须能定位到有效资料。"""
from itertools import product
import json

import pytest

from app.schemas.search import Requirement, SearchGroup
from app.services.search.evidence import Check, conflict, direct_check, evaluate, evidence, proof
from app.services.search.plan import Plan, build_plan
from app.services.search.recall import Pool, collect
from app.services.search.scoring import Candidate, category_terms


def test_category_interpretation_and_verification_share_boundaries():
    value = "户外旅行背包、护照夹 / Travel Mug"
    terms = category_terms(value)
    assert terms == {"户外旅行背包", "旅行背包", "背包", "护照夹", "travel mug"}
    rows = [[0, "kind", "单品"], [0, "category", value]]
    for query in ("旅行背包", "背包", "护照夹", "Travel Mug"):
        plan, _ = build_plan(query, None, terms)
        rule, = plan.groups[0].must
        assert (rule.field, rule.span) == ("category", query)
        assert direct_check(1, rows, plan.groups).decision == "pass"
    for query in ("包", "旅行", "Mug", "Travel"):
        assert query.casefold() not in terms
    assert "背包" not in category_terms("背包挂件、适配背包、礼盒附赠背包")


def test_cross_category_matrix_with_disconnected_models():
    categories = {"收纳筐", "护照夹", "风扇", "咖啡壶", "餐垫", "衣架", "胸针", "香薰灯"}
    cases = list(product("红蓝绿白黑黄", sorted(categories)))
    catalog = {i: Candidate(i, f"样品{i}", "", {"category": category, "color": hue+"色"}, {})
               for i, (hue, category) in enumerate(cases)}
    facts = {i: evidence(row, "item", str) for i, row in catalog.items()}
    kinds = {i: "item" for i in catalog}
    for expected, (hue, category) in enumerate(cases):
        for query in (f"{hue}色的{category}", f"{hue}色{category}", f"找一个{hue}色的{category}",
                      f"{hue}{category}", f"{category}，{hue}色的", f"{category}要{hue}色",
                      f"{hue}色的{category}，适合夏天", f"{hue}色的{category}，不要塑料"):
            plan, _ = build_plan(query, None, categories)
            pool = collect(plan, catalog, kinds, {})
            pool.select({pid: 1.0 for pid in pool.scores}, lambda _: True, 60)
            matches = [pid for pid in pool.shortlist if direct_check(1, facts[pid], plan.groups).decision == "pass"]
            assert matches == ([] if "夏天" in query or "塑料" in query else [expected]), query


def rule(index, key, span, target="product"):
    return Requirement(id=index, field=key, span=span, target=target)


def passed(*support, equivalent=()):
    return Check(index=1, group=1, decision="pass", support=[list(p) for p in support], equivalent=list(equivalent))


def test_identity_shape_preference_and_exclusion_are_distinct():
    group = SearchGroup(id=1, must=[rule(1, "category", "蓝牙音箱"), rule(2, "appearance", "磁带造型")],
                        prefer=[rule(3, "color", "红色")], exclude=[rule(4, "kind", "套装")])
    query = "给我找磁带造型的蓝牙音箱，红色优先，不要套装"
    plan, reusable = build_plan(query, Plan(groups=[group]), set())
    assert reusable and plan.groups == [group]
    rows = [[0, "kind", "单品"], [0, "category", "蓝牙音响"], [0, "description", "机身为卡带外形"], [0, "color", "黑色"]]
    check = passed((1, 2), (2, 3), (4, 1), equivalent=[1])
    assert proof(check, group, rows) == "品类「蓝牙音响」 · 描述「机身为卡带外形」 · 类型「单品」"
    assert not proof(check, group, [[0, "kind", "套装"], *rows[1:]])
    assert not proof(check, group, [rows[0], [0, "category", "蓝牙音箱收纳包"], *rows[2:]])
    assert not proof(passed((1, 4), (2, 3), (4, 1)), group, rows)
    assert not proof(passed((1, 2), (4, 1), equivalent=[1]), group, rows)
    assert not proof(passed((1, 2), (2, 3), equivalent=[1]), group, rows)
    assert not proof(passed((1, 2), (2, 3), (4, 1)), group, rows)


def test_different_members_cannot_cover_the_same_object_and_cannot_reuse_one_member():
    group = SearchGroup(id=1, must=[
        rule(1, "kind", "套装"), rule(2, "category", "笔筒", "member1"), rule(3, "color", "红色", "member1"),
        rule(4, "category", "记事本", "member2"), rule(5, "color", "蓝色", "member2"),
    ])
    rows = [[0, "kind", "套装"], [0, "color", "红色、蓝色"], [1, "category", "笔筒"], [1, "color", "中国红"],
            [2, "category", "记事本"], [2, "color", "湖蓝"]]
    check = passed((1, 1), (2, 3), (3, 4), (4, 5), (5, 6))
    assert proof(check, group, rows)
    assert not proof(check, group, [*rows[:4], [1, "category", "记事本"], [1, "color", "湖蓝"]])
    assert not proof(passed((1, 1), (2, 3), (3, 2), (4, 5), (5, 6)), group, rows)
    swapped = [*rows[:3], [1, "color", "蓝色"], rows[4], [2, "color", "红色"]]
    assert not proof(check, group, swapped)
    assert not proof(passed((1, 1), (2, 3), (3, 6), (4, 5), (5, 4)), group, swapped)


def test_proof_rejects_scope_errors_and_cannot_assume_missing_material_is_safe():
    group = SearchGroup(id=1, must=[rule(1, "category", "餐具")], exclude=[rule(2, "material", "塑料")])
    rows = [[0, "kind", "单品"], [0, "category", "餐具"], [0, "name", "旅行餐具"]]
    assert not proof(passed((1, 2), (2, 3)), group, rows)
    assert not proof(passed((1, 2), (2, 4)), group, rows)
    rows.append([0, "material", "不锈钢"])
    assert proof(passed((1, 2), (2, 4)), group, rows)
    assert not proof(passed((1, 2), (2, 4), (2, 4)), group, rows)
    assert not proof(passed((1, 2), (2, 4), (3, 1)), group, rows)


def test_units_and_shades_veto_only_deterministic_contradictions():
    capacity = rule(1, "size", "0.5 L")
    assert conflict(capacity, {"size": "500毫升"}, True)
    assert conflict(capacity, {"size": "600ml"}, False)
    assert not conflict(capacity, {"size": "高20厘米"}, False)
    assert conflict(rule(1, "color", "红色"), {"color": "中国红"}, True)
    assert not conflict(rule(1, "color", "红色"), {"color": "朱砂色"}, False)


def test_malformed_verdict_and_intent_issue_do_not_display_unverified_items():
    group = SearchGroup(id=1, must=[rule(1, "category", "背包"), rule(2, "color", "红色")])
    payload = [{"index": 1, "evidence": {1: [0, "kind", "单品"], 2: [0, "category", "雨伞"], 3: [0, "color", "红色"]}}]
    check = passed((1, 2), (2, 3)).model_dump()
    def verify(checks, order, **kwargs):
        return evaluate(json.dumps(dict(checks=checks, order=order, **kwargs)), payload, [group], False)
    assert verify([check], [1]).disputed == [1]
    assert not verify([check], [1], intent_issue="遗漏主体").reasons
    assert verify([], []).status == "partial"
    assert verify([{"index": 1, "decision": "unknown"}], []).status == "uncertain"
    assert verify([{"index": 1, "decision": "conflict"}], []).status == "verified"
    for checks, order in (([check], [True]), ([check, check], [1]), ([check], [2]), ([check], [1, 1])):
        with pytest.raises(ValueError):
            verify(checks, order)


def test_protect_rare_group_strong_subject_and_vector_only_after_compression():
    ranked = list(range(1, 61))
    pool = Pool(keywords=[58, 57, *ranked[:40]], vectors=[59, 60, *ranked[:40]],
                best_group={i: 2 if i == 56 else 1 for i in ranked})
    kept = pool.compress(ranked)
    assert kept[:14] == ranked[:14] and len(set(kept)) == 20
    assert {56, 57, 58, 59, 60} <= set(kept)


def test_additional_scene_preserves_primary_subject_even_if_misplaced():
    misplaced = SearchGroup(id=1, must=[rule(1, "color", "黑色"), rule(2, "usage_scene", "夏季")],
                            prefer=[rule(3, "material_name", "挂脖风扇")])
    plan, _ = build_plan("黑色的挂脖风扇，适合夏季", Plan(groups=[misplaced]), set())
    assert plan.groups[0].must[-1].field == "category" and not plan.groups[0].prefer
    assert "黑色" not in plan.edited(["rule:1:1"]).effective_query()


def test_missing_or_invented_group_text_is_untrusted():
    for head in ("礼物", "门锁"):
        group = SearchGroup(id=1, must=[rule(1, "category", head)])
        with pytest.raises(ValueError):
            build_plan("防水门锁，适合户外", Plan(groups=[group]), set())


def test_dedicated_rerank_and_one_disputed_verification_do_not_bypass_original_rules():
    from types import SimpleNamespace
    from app.services.search import Redactor, SearchService

    ids = list(range(1, 31))
    pool = Pool(keywords=ids[:25], vectors=ids[25:], best_group={i: 1 for i in ids}, shortlist=ids)
    catalog = {i: Candidate(i, f"样品 {i}", "", {"category": "花瓶", "color": "绿色"}, {}) for i in ids}
    products = {i: SimpleNamespace(kind="item") for i in ids}
    plan, _ = build_plan("绿色花瓶", None, set())
    calls = []

    class Client:
        rerank_available = review_available = True

        def search_rerank(self, query, documents):
            calls.append(("rerank", len(documents)))
            assert query == "绿色花瓶" and all("category 花瓶" in text for text in documents)
            return list(reversed(ids))

        def search_chat(self, task, data):
            calls.append((task, len(data["candidates"])))
            first = data["candidates"][0]
            assert first["index"] == 1 and [0, "name", "样品 30"] in first["evidence"].values()
            assert data["groups"] == [g.model_dump() for g in plan.groups]
            check = passed((1, 4), (2, 3)).model_dump() if task == "review" else passed((1, 4)).model_dump()
            other = [{"index": row["index"], "decision": "conflict"} for row in data["candidates"][1:]]
            return json.dumps({"order": [1], "checks": [check, *other]})

    service = SearchService(SimpleNamespace(client=Client, auth=None), None, None)
    selected, review = service._rank(pool, catalog, products, {}, "绿色花瓶", "绿色花瓶", plan,
                                     plan.groups, Redactor([]), [], list)
    assert len(selected) == 20 and list(review.reasons) == [30]
    assert review.status == "verified" and review.counts["pass"] == 1
    assert calls == [("rerank", 30), ("rank", 20), ("review", 1)]


def test_custom_project_and_product_codes_are_local_but_product_specs_are_retained():
    from app.services.search import Redactor
    redactor = Redactor([], ["AC-2024", "P001"])
    phrase = "找AC-2024-003或P001里的IP68防水收纳包，A4尺寸"
    assert redactor.codes.findall(phrase) == ["AC-2024-003", "P001"]
    assert redactor.clean(phrase) == "找[已省略]或[已省略]里的IP68防水收纳包，A4尺寸"
