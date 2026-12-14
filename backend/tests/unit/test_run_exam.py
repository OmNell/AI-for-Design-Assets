import json
import sys

import httpx
import pytest

from scripts import run_exam


def test_exam_compares_the_same_cases_and_keeps_errors_in_the_denominator(tmp_path, monkeypatch, capsys):
    exam = tmp_path / "exam.yaml"
    exam.write_text(
        "dataset: 对比\ncases:\n  - {query: 材质, products: [P001-002]}\n  - {query: 空题, empty: true}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["run_exam.py", "--user", "测试", "--exam", str(exam),
                                    "--input-price", "2", "--output-price", "4"])
    monkeypatch.setattr(run_exam, "getpass", lambda _: "测试密码")
    requests = []

    def mock_search(request):
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={})
        body = json.loads(request.content)
        query, mode = body["query"], body["mode"]
        requests.append((mode, query))
        assert body["include_candidates"]
        if mode == "semantic" and query == "空题":
            return httpx.Response(503)
        products = [{"product_code": "P001-002"}] if mode == "semantic" else []
        return httpx.Response(200, json={
            "mode": mode, "products": products, "projects": [],
            "candidate_codes": ["P001-002"] if query == "材质" else [],
            "project_candidate_codes": [], "degraded": mode == "semantic",
            "keyword_candidate_codes": ["P001-002"] if mode == "quick" and query == "材质" else [],
            "vector_candidate_codes": ["P001-002"] if mode == "semantic" and query == "材质" else [],
            "usage": [{"input_tokens": 100, "output_tokens": 50}] if mode == "semantic" else [],
        })

    make_client = httpx.Client
    monkeypatch.setattr(run_exam.httpx, "Client", lambda **options: make_client(transport=httpx.MockTransport(mock_search), **options))
    assert run_exam.main() == 1
    assert requests == [("quick", "材质"), ("quick", "空题"), ("semantic", "材质"), ("semantic", "空题")]
    result = json.loads(capsys.readouterr().out)["modes"]
    quick, semantic = result["quick"], result["semantic"]
    assert quick["candidate_recall"] == 1 and quick["top10_hit_rate"] == 0
    assert quick["misses"][0]["reason"] == "进入候选但未进入前十"
    assert quick["empty_accuracy"] == 1 and quick["ai_calls"] == 0
    assert semantic["top10_hit_rate"] == 1 and semantic["degraded_queries"] == semantic["errors"] == 1
    assert semantic["empty_accuracy"] == 0 and semantic["ai_calls"] == 1
    assert quick["product_recall_by_lane"]["totals"]["keyword_only"] == 1
    assert semantic["product_recall_by_lane"]["cases"][0]["vector_only"] == ["P001-002"]
    assert semantic["estimated_cost"] == pytest.approx(0.0004)


def _result(products=(), projects=(), *, status="verified", candidates=None, verification=None):
    return {
        "products": [{"product_code": code} for code in products],
        "projects": [{"project_code": code} for code in projects],
        "candidate_codes": list(products if candidates is None else candidates),
        "project_candidate_codes": list(projects),
        "verification_status": status,
        "verification_candidate_codes": verification,
    }


def test_exam_exposes_wrong_products_even_when_each_query_has_a_top_hit():
    other = [f"同色异类{i}" for i in range(9)]
    responses = {
        "主体和颜色": _result(["甲", *other]),
        "单个结果": _result(["乙"]),
        "只有项目匹配": _result(["丙"], ["项目1"]),
    }
    result = run_exam.evaluate([
        {"query": "主体和颜色", "products": ["甲"], "forbidden_products": other},
        {"query": "单个结果", "products": ["乙"]},
        {"query": "只有项目匹配", "products": ["丁"], "projects": ["项目1"]},
    ], responses.__getitem__)
    products, projects = result["product_metrics"], result["project_metrics"]
    assert result["top10_hit_rate"] == projects["display_precision"] == 1
    assert products["display_precision"] == pytest.approx((0.1 + 1 + 0) / 3)
    assert products["displayed"] == 12 and products["relevant"] == 2
    assert products["candidate_recall"] == products["top10_hit_rate"] == pytest.approx(2 / 3)
    assert products["forbidden_queries"] == 1 and products["forbidden_results"] == 9
    assert products["wrong_only"] == 1 and products["empty"] == 0
    assert result["diagnostics"][0]["products"]["forbidden"] == other
    assert result["diagnostics"][1]["products"]["not_recalled"] == ["丁"]


def test_exam_tracks_which_correct_items_disappear_before_or_after_verification():
    responses = {
        "分组": _result(["甲", "乙"], candidates=["甲", "丙", "乙", "丁"], verification=["甲", "丙", "乙"]),
        "唯一正例": _result([], candidates=["甲", "乙"], verification=["乙"]),
        "编号": _result(["丁"], status="not_applicable", verification=[]),
        "开放题": _result(["乙", "未知项"], candidates=["甲", "乙"], verification=["乙"]),
    }
    result = run_exam.evaluate([
        {"query": "分组", "products": ["甲", "丙", "丁"], "allowed_products": ["乙"],
         "product_groups": [["甲", "丙"], ["丁"]]},
        {"query": "唯一正例", "products": ["甲"]},
        {"query": "编号", "products": ["丁"]},
        {"query": "开放题", "products": ["甲"], "complete": False, "forbidden_products": ["乙"]},
    ], responses.__getitem__)
    assert result["verification"]["retention"] == 2 / 4
    assert result["verification"]["single_positive"] == result["verification"]["lost_only_positive"] == 1
    assert result["product_groups"] == {"hits": 1, "total": 2, "coverage": 0.5}
    assert result["product_metrics"]["display_precision"] == 1
    assert result["product_metrics"]["precision_cases"] == 2
    assert result["product_metrics"]["forbidden_results"] == 1
    assert result["product_metrics"]["empty"] == 1
    assert result["diagnostics"][0]["products"]["lost_before_verification"] == ["丁"]
    assert result["diagnostics"][0]["products"]["verification_not_shown"] == ["丙"]


def test_exam_incomplete_queries_cannot_succeed_by_returning_nothing_or_a_local_hit():
    responses = {
        "合法空结果": _result(status="no_candidates"),
        "需澄清": _result(status="uncertain"),
        "本地": _result(["甲"], status="local"),
        "不完整": _result(status="partial"),
        "错误项目": _result([], ["项目1"]),
        "接口错误": _result([], verification=["越界"]),
    }
    result = run_exam.evaluate([
        {"query": "合法空结果", "empty": True},
        {"query": "需澄清", "empty": True},
        {"query": "本地", "products": ["甲"]},
        {"query": "不完整", "products": ["乙"]},
        {"query": "错误项目", "empty": True, "forbidden_projects": ["项目1"]},
        {"query": "接口错误", "products": ["丙"]},
    ], responses.__getitem__)
    assert result["empty_accuracy"] == pytest.approx(1 / 3)
    assert result["top10_hit_rate"] == 0
    products = result["product_metrics"]
    assert products["errors"] == 1 and products["incomplete"] == 2
    assert products["candidate_recall"] == pytest.approx(1 / 3)
    assert products["miss_rate"] == 1 and products["empty"] == 0
    assert result["project_metrics"]["forbidden_queries"] == 1
    assert result["verification"]["retention"] is None


@pytest.mark.parametrize("fields", [
    {"forbidden_products": ["甲"]},
    {"product_groups": [["乙"]]},
    {"products": "甲"},
    {"allowed_products": ["乙"], "forbidden_products": ["乙"]},
])
def test_exam_rejects_inconsistent_labels_before_searching(fields):
    with pytest.raises(ValueError):
        run_exam.evaluate([{"query": "校验", "products": ["甲"], **fields}], lambda _: pytest.fail())


def test_exam_reports_per_category_recall_verification_and_usage_including_failed_calls():
    answer = _result(["甲"])
    answer["verification_counts"] = {"pass": 1, "conflict": 3}
    answer["usage"] = [
        {"model": "普通", "kind": "query", "success": True, "input_tokens": 6, "output_tokens": 2},
        {"model": "复核", "kind": "rank", "success": False, "input_tokens": 8, "output_tokens": 0},
    ]
    result = run_exam.evaluate([
        {"query": "有结果", "category": "小众品类", "products": ["甲"]},
        {"query": "接口失败", "category": "小众品类", "products": ["乙"]},
    ], {"有结果": answer}.__getitem__)
    assert result["product_metrics"]["candidate_recall_by_category"]["小众品类"] == {
        "recalled": 1, "expected": 2, "candidate_recall": 0.5,
    }
    assert result["verification"]["counts"] == {"pass": 1, "conflict": 3}
    assert result["ai_calls"] == 2 and result["input_tokens"] == 14
    rank = next(row for row in result["usage_by_model"] if row["kind"] == "rank")
    assert rank["model"] == "复核" and rank["failures"] == rank["calls"] == 1


def test_v21_separates_false_high_scores_from_weak_references_and_checks_order():
    reply = _result(["A", "B", "C"], status="local")
    reply["scoring_version"] = "2.1-test"
    for product, score in zip(reply["products"], (99, 90, 35)):
        product["score"] = score
    report = run_exam.evaluate([dict(query="露营", products=["A"], allowed_products=["C"], forbidden_products=["B"],
                            levels={"A": 90, "C": 30}, before=[["C", "A"]])], lambda _: reply)
    assert report["false_high_rate"] == .5 and report["zero_rate"] == 0
    assert report["scoring_errors"] == [dict(query="露营", order=["C", "A"])]
