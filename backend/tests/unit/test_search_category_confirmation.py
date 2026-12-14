"""核验结论和证据完备、仅漏报品类等价时的恢复边界。"""
import json
from types import SimpleNamespace

import pytest

from app.schemas.search import Requirement, SearchGroup
from app.services.search import Redactor, SearchService
from app.services.search.evidence import direct_check, evaluate
from app.services.search.plan import Plan
from app.services.search.recall import Pool, collect
from app.services.search.scoring import Candidate, spoken_category


def group_for(subject):
    return SearchGroup(id=1, must=[Requirement(id=1, field="color", span="蓝色"),
                                  Requirement(id=2, field="category", span=subject)])


def verify(*, subject="杯子", category="运动水杯、保温杯", color="蓝色、白色、灰色",
           kind="单品", owner=0, **changes):
    rows = [[0, "kind", kind], [0, "name", "样品"], [0, "category", category],
            [0, "material", "不锈钢"], [owner, "color", color]]
    check = {"index": 1, "group": 1, "decision": "pass", "support": [[1, 5], [2, 3]], **changes}
    raw = json.dumps({"checks": [check], "order": [1] if check["decision"] == "pass" else []})
    return evaluate(raw, [{"evidence": dict(enumerate(rows, 1))}], [group_for(subject)], False, [87])


@pytest.mark.parametrize("declaration", [{}, {"equivalent": []}, {"equivalent": [1]}, {"equivalent": [2]}])
def test_original_color_first_evidence_with_no_query_synonyms(declaration):
    review = verify(**declaration)
    assert review.reasons == {87: "主色「蓝色、白色、灰色」 · 品类「运动水杯、保温杯」"}
    assert review.status == "verified" and not review.questions and not review.disputed


@pytest.mark.parametrize("changes", [
    {"decision": "conflict"}, {"decision": "unknown"}, {"missing": [1]}, {"color": "红色"},
    {"support": [[1, 5]]}, {"support": [[1, 5], [2, 2]]}, {"support": [[1, 4], [2, 3]]},
    {"owner": 1}, {"equivalent": [9]}, {"category": "水杯包装盒", "equivalent": [2]},
    {"category": "运动水杯套装", "kind": "套装", "equivalent": [2]},
    {"category": "运动水杯套装", "kind": "套装"}, {"category": "水杯盖", "equivalent": [2]},
    {"category": "水杯包装盒"}, {"category": "礼盒附赠水杯、赠品保温杯"},
])
def test_missing_declaration_cannot_repair_rejections_or_bad_evidence(changes):
    review = verify(**changes)
    assert not review.reasons and not review.questions


def test_valid_subtype_may_have_a_different_suffix():
    assert verify(subject="篮子", category="竹编篮筐", equivalent=[2]).outcomes == {87: "pass"}


def test_spoken_word_boost_protects_recall_but_never_bypasses_verification():
    assert not spoken_category("杯子", "运动水杯、运动水杯", "样品")
    assert spoken_category("椅子", "折叠椅", "便携折叠椅")
    catalog = {i: Candidate(i, "样品", "", {"color": "蓝色", "category": "浴巾"}, {}) for i in range(100)}
    catalog[101] = Candidate(101, "样品", "", {"color": "蓝色", "category": "户外折叠椅、休闲椅"}, {})
    plan = Plan(groups=[group_for("椅子")])
    pool = collect(plan, catalog, dict.fromkeys(catalog, "item"), {})
    pool.select({}, lambda _: True, 60)
    assert pool.shortlist[0] == 101
    rows = [[0, "kind", "单品"], [0, "category", "户外折叠椅、休闲椅"], [0, "color", "蓝色"]]
    assert direct_check(1, rows, plan.groups).decision == "unknown"


@pytest.mark.parametrize("checks", [[], [{"index": True, "relation": "same"}],
                                    [{"index": 2, "relation": "subtype"}],
                                    [{"index": 1, "relation": "same"}] * 2,
                                    [{"index": 1, "relation": "same", "color": "蓝色"}]])
def test_category_followup_rejects_ambiguous_or_extra_claims(checks):
    review = verify(category="运动毛巾")
    with pytest.raises(ValueError):
        review.apply_categories([87], json.dumps({"checks": checks}))
    assert review.disputed == [87] and not review.reasons


@pytest.mark.parametrize(("reply", "outcome"), [
    ("same", "pass"), ("subtype", "pass"), ("unknown", "unknown"), ("different", "conflict"),
    ("invalid", "unreviewed"),
])
def test_category_followup_rechecks_visibility_and_only_receives_category_pairs(reply, outcome):
    plan = Plan(groups=[group_for("充电宝")])
    calls, warnings = [], []
    ids = [37, 51, 89]
    catalog = {i: Candidate(i, "样品", "", {"category": "移动电源", "color": "蓝色"}, {}) for i in ids}

    class Client:
        review_available = False
        category_check_available = True

        def search_chat(self, task, data):
            calls.append(task)
            if task == "rank":
                return json.dumps({"order": [1, 2], "checks": [
                    {"index": i, "group": 1, "decision": "pass", "support": [[1, 4], [2, 3]]}
                    for i in (1, 2)] + [{"index": 3, "decision": "conflict"}]})
            assert data == {"pairs": [{"index": 1, "requested": "充电宝", "actual": "移动电源"}]}
            return json.dumps({"checks": [{"index": 1, "relation": reply}]})

    service = SearchService(SimpleNamespace(client=Client, auth=None), None, None)
    products = {i: SimpleNamespace(kind="item") for i in ids}
    _, review = service._rank(Pool(shortlist=ids), catalog, products, {}, "蓝色充电宝", "蓝色充电宝",
                              plan, plan.groups, Redactor([]), warnings,
                              lambda selected: [i for i in selected if not calls or i != 37])
    assert calls == ["rank", "category"]
    assert bool(warnings) == (reply == "invalid")
    assert review.outcomes == {37: "unreviewed", 51: outcome, 89: "conflict"}
    assert list(review.reasons) == ([51] if outcome == "pass" else [])
    assert review.disputed == ([37, 51] if reply == "invalid" else [37])
