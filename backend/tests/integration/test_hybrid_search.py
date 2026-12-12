"""从模拟上传和双审正式入库到检索、索引切换的回归。"""
import json

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.db.models import AiCall, Job, Product, ProductEmbedding, Project, SearchClick, SearchLog, Setting
from app.services.ai.client import AiCallError
from app.services.ingest.vectors import FORMAL_MODEL
from app.services.nas import NasPermissionDenied
from test_ai_pipeline import confirm, uploaded
from test_ingest import app_for, progress, start
from test_review import confirm_fields
from test_two_stage_review import ALL, CATALOG, Flow


@pytest.fixture
def published_search(settings, tmp_path):
    app = app_for(settings, tmp_path)
    with TestClient(app) as client:
        flow = Flow(client, ["单品/陶瓷红杯.jpg", "单品/磨砂雨伞.jpg", "套装/商务礼盒.jpg"])
        start(flow)
        assert app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        yield flow


def search(flow, query, actor="one", **extra):
    result = flow.call(actor, "POST", "/api/search", {"query": query, **extra})
    assert result.status_code == 200, result.text
    return result.json()


def assert_hit_main_files(flow, hits):
    assert hits
    with flow.client.app.state.database.session() as session:
        file_by_product = dict(session.execute(select(Product.id, Product.file_id)
            .where(Product.id.in_(row["id"] for row in hits))).all())
    assert any(pid != fid for pid, fid in file_by_product.items())
    assert {row["id"]: row["file_id"] for row in hits} == file_by_product


def test_exact_queries_are_local_and_log_clicks(published_search):
    flow = published_search
    project = search(flow, "P001")
    product = search(flow, "P001-001")
    assert project["exact"] and project["projects"][0]["project_code"] == "P001" and project["usage"] == []
    assert product["exact"] and product["products"][0]["product_code"] == "P001-001" and product["usage"] == []
    assert search(flow, "P999-001")["products"] == []
    assert search(flow, "P001", won=False)["projects"] == []
    assert_hit_main_files(flow, product["products"])
    row = product["products"][0]
    assert flow.call("one", "GET", "/l/" + row["url"].rsplit("/", 1)[1]).json()["target_id"] == row["id"]
    assert flow.call("one", "GET", f"/api/products/{row['id']}").status_code == 200
    body = {"search_id": product["search_id"], "kind": "product", "id": row["id"]}
    assert flow.call("other", "POST", "/api/search/click", body).status_code == 404
    assert flow.call("one", "POST", "/api/search/click", body).status_code == 204
    with flow.client.app.state.database.session() as session:
        assert session.get(SearchLog, product["search_id"]).ai_usage == []
        assert session.scalar(select(SearchClick)).target_id == row["id"]


def test_query_cache_hint_and_model_revision(published_search):
    flow = published_search
    result = search(flow, "瓷器")
    assert result["conditions"]["fields"]["material"] == ["陶瓷", "瓷器"]
    assert result["keyword_candidates"] >= 1
    assert any(call["kind"] == "search_query" for call in result["usage"])
    cached = search(flow, "瓷器")
    assert all(call["kind"] != "search_query" for call in cached["usage"])
    assert_hit_main_files(flow, result["products"])
    assert_hit_main_files(flow, cached["products"])
    before = flow.call("admin", "GET", "/api/admin/tag-fields").json()
    fields = [{key: item[key] for key in ("key", "hint", "sort_order")} for item in before["fields"]]
    fields[0]["hint"] += "。搜索说明更新"
    assert flow.call("admin", "PUT", "/api/admin/tag-fields", {"version": before["version"], "fields": fields}).status_code == 200
    refreshed = search(flow, "瓷器")
    assert any(call["kind"] == "search_query" for call in refreshed["usage"])
    flow.client.app.state.settings.ai.model_text_version = "2026-11-19"
    assert any(call["kind"] == "search_query" for call in search(flow, "瓷器")["usage"])


def test_hybrid_rank_filters_permissions_and_invalid_ids(published_search, monkeypatch):
    flow = published_search
    app = flow.client.app
    login = app.state.auth.context(flow.cookies["one"], "测试")
    fs = app.state.auth.pool.get(login.session_id)
    raw = fs._open_raw

    def restricted(path, mode):
        if path.endswith("商务礼盒.jpg"):
            raise NasPermissionDenied("模拟文件的单独读取限制")
        return raw(path, mode)

    monkeypatch.setattr(fs, "_open_raw", restricted)
    client = app.state.ai.client()
    calls = []

    def artificial(task, payload):
        if task == "query":
            return json.dumps({"fields": {"material": ["陶瓷"]}, "keywords": [], "exclude": []})
        calls.extend(payload["candidates"])
        return json.dumps({"checks": [{"index": 1, "decision": "pass", "group": 1, "support": [[1, 2]]},
                                      {"index": 1, "decision": "unknown"}, {"index": 90, "decision": "unknown"}],
                           "order": [1]})

    with app.state.database.session() as session:
        match = session.scalar(select(ProductEmbedding).join(Product).where(Product.display_name == "陶瓷红杯"))
        import struct
        selected = list(struct.unpack(f"<{match.dimension}f", match.embedding))
    monkeypatch.setattr(client, "embed", lambda *_: selected)
    monkeypatch.setattr(client, "search_chat", artificial)
    found = search(flow, "陶瓷")
    assert found["keyword_candidates"] >= 1 and found["vector_candidates"] >= 1
    assert found["degraded"] and found["permission_filtered"]
    assert len(found["candidate_codes"]) == len(set(found["candidate_codes"]))
    assert calls and "商务礼盒" not in json.dumps(calls, ensure_ascii=False)
    assert all(set(row) == {"index", "evidence"} for row in calls)
    assert found["verification_status"] == "local"
    assert all("商务礼盒" not in row["related"] for row in found["products"])
    assert found["products"][0]["matches"]


def test_rank_query_vector_failures_preserve_local_results(published_search, monkeypatch):
    flow = published_search
    client = flow.client.app.state.ai.client()

    def broken(task, payload):
        if task == "query":
            return '{"fields":{"unknown":["非法字段"]}}'
        raise AiCallError("模拟重排失败")

    monkeypatch.setattr(client, "search_chat", broken)
    monkeypatch.setattr(client, "embed", lambda *_: [1.0, 0.0])
    result = search(flow, "陶瓷")
    assert result["products"] and result["degraded"] and result["vector_candidates"] == 0
    assert_hit_main_files(flow, result["products"])
    assert len(result["warnings"]) == 3
    assert search(flow, "陶瓷", remove=["keyword:陶瓷"])["products"] == []
    with flow.client.app.state.database.session() as session:
        assert session.scalar(select(Setting).where(Setting.key == FORMAL_MODEL)).value["generation"] == 1


def test_concrete_product_query_keeps_uncertain_candidates_for_verification_and_explicit_relaxation(settings, tmp_path, monkeypatch):
    from app.services.ai.client import FakeAiClient

    catalog = {"蓝色毛巾": ("毛巾", "蓝色"), "白色毛巾": ("毛巾", "白色"),
               "蓝色水杯": ("水杯", "蓝色"), "蓝色毛巾架": ("毛巾架", "蓝色")}
    generate = FakeAiClient.generate

    def tag(self, image, fields, items=None, filename="", **kwargs):
        response = json.loads(generate(self, image, fields, items, filename, **kwargs))
        category, color = catalog[filename.removesuffix(".jpg")]
        response["tags"].update(category=category, color=color)
        return json.dumps(response, ensure_ascii=False)

    monkeypatch.setattr(FakeAiClient, "generate", tag)
    # 全部商品向量完全相同，向量通路本身无法排除同色水杯、毛巾架。
    monkeypatch.setattr(FakeAiClient, "embed", lambda *_: [1.0, 0.0, 0.0])
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, [f"单品/{name}.jpg" for name in catalog])
        start(flow)
        assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        exact = search(flow, "蓝色的毛巾", include_candidates=True)
        assert set(exact["conditions"]["required_fields"]) == {"category", "color"}
        assert [item["name"] for item in exact["products"]] == ["蓝色毛巾"]
        codes = [exact["products"][0]["product_code"]]
        # 主色明确冲突时两路都排除。异名和同色干扰可入围，只能放行满足整组条件的商品。
        assert set(exact["vector_candidate_codes"]) == set(exact["keyword_candidate_codes"])
        assert len(exact["vector_candidate_codes"]) == 3
        assert set(codes) < set(exact["verification_candidate_codes"]) == set(exact["candidate_codes"])
        assert exact["verification_counts"]["pass"] == 1 and exact["verification_status"] == "verified"

        relaxed = search(flow, "蓝色的毛巾", remove=["color"])
        assert relaxed["conditions"]["required_fields"] == ["category"]
        assert {item["name"] for item in relaxed["products"]} == {"蓝色毛巾", "白色毛巾"}
        preferred = search(flow, "毛巾，最好是蓝色")
        assert preferred["conditions"]["required_fields"] == ["category"]
        assert [item["name"] for item in preferred["products"]] == ["蓝色毛巾", "白色毛巾"]

        model = client.app.state.ai.client()

        def offline(*args):
            raise AiCallError("模拟模型不可用")

        monkeypatch.setattr(model, "search_chat", offline)
        monkeypatch.setattr(model, "embed", offline)
        # 使用尚未缓存的查询，验证查询理解、向量和排序均降级时的行为。
        offline_result = search(flow, "找一个蓝色的毛巾")
        assert offline_result["degraded"]
        assert [item["name"] for item in offline_result["products"]] == ["蓝色毛巾"]
        assert search(flow, "绿色的毛巾")["products"] == []


def test_paper_size_survives_redaction_and_constrains_both_lanes(settings, tmp_path, monkeypatch):
    from app.services.ai.client import FakeAiClient
    generate = FakeAiClient.generate
    original = FakeAiClient.search_chat

    def tag(self, image, fields, items=None, filename="", **kwargs):
        data = json.loads(generate(self, image, fields, items, filename, **kwargs))
        data["tags"].update(category="文件夹", size=filename[:2])
        return json.dumps(data, ensure_ascii=False)

    def parse(self, task, data):
        if task == "query":
            return json.dumps({"fields": {"category": ["文件夹"], "size": ["A4", "ZZ99", "P001"]},
                               "required_fields": ["category", "size"]})
        return original(self, task, data)

    monkeypatch.setattr(FakeAiClient, "generate", tag)
    monkeypatch.setattr(FakeAiClient, "search_chat", parse)
    monkeypatch.setattr(FakeAiClient, "embed", lambda *_: [1., 0., 0.])
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, ["单品/A4文件夹.jpg", "单品/A5文件夹.jpg"])
        start(flow)
        assert client.app.state.jobs.wait_idle(8)
        for query in ("文件夹，明确要求 A4", "文件夹，明确要求 A4", "只要尺寸是 A4 的文件夹"):
            result = search(flow, query, include_candidates=True)
            assert set(result["conditions"]["required_fields"]) == {"category", "size"}
            assert result["conditions"]["fields"]["size"] == ["A4"]
            assert [p["name"] for p in result["products"]] == ["A4文件夹"]
            assert result["vector_candidate_codes"] == result["keyword_candidate_codes"] == [result["products"][0]["product_code"]]
        assert search(flow, "P001-001")["usage"] == []
        assert search(flow, "ZZ99")["usage"] == []


def test_ranker_can_return_fewer_or_no_products(published_search, monkeypatch):
    flow = published_search
    model = flow.client.app.state.ai.client()
    selected = [1]

    def rank(task, payload):
        if task == "query":
            return json.dumps({"fields": {}, "keywords": ["陶瓷", "磨砂", "商务"], "required_fields": []})
        assert len(payload["candidates"]) > 1
        checks = [{"index": row["index"], "decision": "pass", "group": 1, "support": [[1, 2]]}
                  if row["index"] in selected else {"index": row["index"], "decision": "conflict"}
                  for row in payload["candidates"]]
        return json.dumps({"checks": checks, "order": selected})

    monkeypatch.setattr(model, "search_chat", rank)
    assert len(search(flow, "找设计参考")["products"]) == 1
    selected.clear()
    empty = search(flow, "找设计参考")
    assert empty["products"] == [] and empty["verification_status"] == "verified"


def publish_followup(flow):
    client = flow.client
    flow.sign_in("one")
    result = confirm(client, uploaded(client, ["单品/新陶瓷.jpg"], project_code="P002"))
    flow.bid = result["id"]
    flow.batch, flow.base = f"/api/batches/{flow.bid}", f"/api/review/{flow.bid}"
    item = client.get(flow.batch + "/products").json()["products"][0]
    confirm_fields(client, flow.batch, item)
    assert flow.call("one", "POST", flow.batch + "/submit", {}).status_code == 200
    for reviewer in ("first", "final"):
        assert flow.audit(reviewer, "claim").status_code == 200
        assert flow.audit(reviewer, "pass", ALL).status_code == 200
    assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"


def test_blue_green_switch_rollback_and_unavailable_candidate(published_search, monkeypatch):
    flow = published_search
    app = flow.client.app
    base = "/api/admin/vector-indexes"
    assert flow.call("one", "GET", base).status_code == 403
    assert flow.call("admin", "GET", base).json()["indexes"][0]["generation"] == 1
    make_client = app.state.ai.client

    def inject(config=None):
        client = make_client(config)
        if config and config.model_embed == "unavailable":
            def broken(*args):
                raise AiCallError("测试：候选不可用")
            monkeypatch.setattr(client, "embed", broken)
        return client

    monkeypatch.setattr(app.state.ai, "client", inject)
    assert flow.call("admin", "POST", base, {"name": "unavailable"}).status_code == 202
    assert app.state.jobs.wait_idle(8)
    assert flow.call("admin", "POST", base + "/2/switch", {}).status_code == 409
    assert search(flow, "陶瓷")["index_generation"] == 1
    # 候选失败时，新项目仍可使用正式模型完成。
    publish_followup(flow)
    status = flow.call("admin", "GET", base).json()["indexes"]
    assert next(row for row in status if row["generation"] == 2)["failures"] == 4
    assert flow.call("admin", "POST", base + "/2/cancel", {}).status_code == 200
    assert flow.call("admin", "POST", base, {"name": "next-embed", "revision": "r2"}).status_code == 202
    assert app.state.jobs.wait_idle(8)
    assert flow.call("admin", "POST", base + "/3/switch", {}).status_code == 200
    served = search(flow, "陶瓷")
    assert served["index_generation"] == 3 and any(call["model"] == "next-embed" for call in served["usage"])
    assert flow.call("admin", "POST", base + "/1/rollback", {}).status_code == 200
    assert search(flow, "陶瓷")["index_generation"] == 1
    with app.state.database.session() as session:
        assert {row.index_generation for row in session.scalars(select(ProductEmbedding))} == {1, 2, 3}


def test_search_exam_demo(settings, tmp_path, monkeypatch):
    from pathlib import Path

    import yaml

    from app.services.ai.client import FakeAiClient
    from scripts.run_exam import evaluate

    known = {
        "陶瓷红杯.jpg": {"material": "陶瓷", "color": "中国红", "style": "极简", "festival": "新年", "usage_scene": "日常居家"},
        "磨砂雨伞.jpg": {"material": "尼龙", "color": "蓝色", "usage_scene": "户外"},
        "商务礼盒.jpg": {"material": "纸板", "color": "牛皮色", "audience": "商务客户"},
    }
    original = FakeAiClient.generate

    def fake(self, image, fields, items=None, filename="", **kwargs):
        result = json.loads(original(self, image, fields, items, filename, **kwargs))
        result["tags"] = {field["key"]: known[filename].get(field["key"], "") for field in fields}
        result["free_text"] = ""
        return json.dumps(result, ensure_ascii=False)

    monkeypatch.setattr(FakeAiClient, "generate", fake)
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, ["单品/磨砂雨伞.jpg", "单品/陶瓷红杯.jpg", "套装/商务礼盒.jpg"])
        start(flow)
        assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        cases = yaml.safe_load((Path(__file__).resolve().parents[1] / "search_exam.yaml").read_text())["cases"]
        compared = {
            mode: evaluate(cases, lambda query: search(flow, query, mode=mode, include_candidates=True), mode=mode)
            for mode in ("quick", "semantic")
        }
    print(json.dumps(compared, ensure_ascii=False))
    for result in compared.values():
        assert result["cases"] == 10 and result["errors"] == 0
        assert result["empty_correct"] == 1
    semantic, quick = compared["semantic"], compared["quick"]
    assert semantic["candidate_recall"] == 1 and semantic["top10_hit_rate"] == 1
    assert 0 < quick["candidate_recall"] < semantic["candidate_recall"]
    assert quick["ai_calls"] == quick["vector_candidates"] == quick["degraded_queries"] == 0


def test_search_scrubs_credentials_and_hides_inactive_assets(published_search, monkeypatch):
    flow = published_search
    app = flow.client.app
    with app.state.database.session() as session:
        session.scalar(select(Product).where(Product.display_name == "商务礼盒")).status = "voided"
        project = session.scalar(select(Project).where(Project.project_code == "P001"))
        project.archive_review = {**project.archive_review, "source_company": "华东创意中心"}
    client = app.state.ai.client()
    original = client.search_chat
    captured = []

    def check_payload(task, data):
        captured.append(json.dumps(data, ensure_ascii=False))
        return original(task, data)

    monkeypatch.setattr(client, "search_chat", check_payload)
    question = "瓷器 酒企 华东创意中心 P001 https://nas.intra/secret password=localsecret"
    result = search(flow, question)
    assert captured and all(all(secret not in raw for secret in ("酒企", "华东创意中心", "P001", "nas.intra", "localsecret", "商务礼盒"))
                            for raw in captured)
    assert all(row["name"] != "商务礼盒" for row in result["products"])
    assert search(flow, "P001-003")["products"] == []
    with app.state.database.session() as session:
        row = session.get(SearchLog, result["search_id"])
        assert all(secret not in row.query for secret in ("localsecret", "酒企", "华东创意中心"))


def test_index_switch_fails_on_inconsistent_row_and_can_retry(published_search):
    flow = published_search
    app = flow.client.app
    base = "/api/admin/vector-indexes"
    assert flow.call("admin", "POST", base, {"name": "next-embed"}).status_code == 202
    assert app.state.jobs.wait_idle(8)
    with app.state.database.session() as session:
        row = session.scalars(select(ProductEmbedding).where(ProductEmbedding.index_generation == 2)).first()
        row.text_hash = "0" * 64
    assert flow.call("admin", "POST", base + "/2/switch", {}).status_code == 409
    assert search(flow, "陶瓷")["index_generation"] == 1
    assert flow.call("admin", "POST", base + "/2/retry", {}).status_code == 200
    assert app.state.jobs.wait_idle(8)
    assert flow.call("admin", "POST", base + "/2/switch", {}).status_code == 200
    assert search(flow, "陶瓷")["index_generation"] == 2


def test_retry_formal_index_keeps_valid_vectors_and_recovers_single_product(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    route = "/api/admin/vector-indexes/1/retry"
    with state.database.session() as session:
        vectors = list(session.scalars(select(ProductEmbedding).order_by(ProductEmbedding.product_id)))
        missing = vectors[0].product_id
        saved = {row.product_id: (row.embedding, row.text_hash, row.attempts) for row in vectors[1:]}
        session.add(AiCall(model=vectors[0].model_id, kind="embed", prompt_tokens=900, duration_ms=1, success=True))
        session.delete(vectors[0])
    assert flow.call("other", "POST", route).status_code == 403
    assert flow.call("admin", "POST", f"{route}?product_id=900000").status_code == 404
    before = flow.call("admin", "GET", "/api/admin/vector-indexes").json()["indexes"][0]
    assert before["estimated_calls"] == 1 and before["retry_product_ids"] == [missing]
    assert before["estimated_input_tokens"] == 1
    client = state.ai.client()
    original_embed = client.embed
    calls = []

    def fail_once(text, batch_id):
        calls.append(text)
        raise AiCallError("模拟模型暂时失败")

    monkeypatch.setattr(client, "embed", fail_once)
    assert flow.call("admin", "POST", route).status_code == 200
    assert state.jobs.wait_idle(8)
    failed = flow.call("admin", "GET", "/api/admin/vector-indexes").json()["indexes"][0]
    assert failed["failures"] == 1 and failed["retry_product_ids"] == [missing]

    def embed(text, batch_id):
        calls.append(text)
        return original_embed(text, batch_id)

    monkeypatch.setattr(client, "embed", embed)
    assert flow.call("admin", "POST", f"{route}?product_id={missing}").status_code == 200
    assert state.jobs.wait_idle(8)
    assert len(calls) == 2
    recovered = flow.call("admin", "GET", "/api/admin/vector-indexes").json()["indexes"][0]
    assert recovered["verified"] and recovered["estimated_calls"] == 0 and recovered["ready"] == len(vectors)
    assert recovered["estimated_input_tokens"] == 0
    assert flow.call("admin", "POST", route).status_code == 200
    with state.database.session() as session:
        current = list(session.scalars(select(ProductEmbedding).where(ProductEmbedding.product_id != missing)))
        assert {row.product_id: (row.embedding, row.text_hash, row.attempts) for row in current} == saved
        assert len(list(session.scalars(select(Job).where(Job.kind == "embed_index")))) == 2
    assert search(flow, "陶瓷")["index_generation"] == 1


def test_required_size_filtered_as_identifier_warns_on_every_request(published_search, monkeypatch):
    flow = published_search
    model = flow.client.app.state.ai.client()
    original = model.search_chat

    def parse(task, data):
        if task == "query":
            return json.dumps({"fields": {"size": ["ZZ99"]}, "required_fields": ["size"]})
        return original(task, data)

    monkeypatch.setattr(model, "search_chat", parse)
    for _ in range(2):
        result = search(flow, "精确尺寸的文件夹")
        assert result["degraded"] and any("必选条件「尺寸」" in note for note in result["warnings"])


def test_verifier_disagreement_evicts_intent_and_never_fills_from_candidates(published_search, monkeypatch):
    flow = published_search
    model = flow.client.app.state.ai.client()
    original = model.search_chat
    calls = []

    def disagree(task, data):
        calls.append(task)
        if task == "query":
            return original(task, data)
        return json.dumps({"intent_issue": "主体可能误读", "checks": [], "order": []})

    monkeypatch.setattr(model, "search_chat", disagree)
    for _ in range(2):
        found = search(flow, "陶瓷")
        assert found["candidate_codes"] and not found["products"]
        assert found["degraded"] and found["verification_status"] == "uncertain"
    assert calls == ["query", "rank", "query", "rank"]


def test_mixed_codes_stay_local_and_do_not_search_outside_the_selected_item(published_search, monkeypatch):
    flow = published_search
    model = flow.client.app.state.ai.client()
    original = model.search_chat
    captured = []

    def check(task, data):
        captured.append(json.dumps(data, ensure_ascii=False))
        return original(task, data)

    monkeypatch.setattr(model, "search_chat", check)
    found = search(flow, "P001-002 陶瓷")
    assert [p["product_code"] for p in found["products"]] == ["P001-002"]
    assert all("P001" not in text and "-002" not in text for text in captured)
    assert search(flow, "P999-001 陶瓷")["products"] == []
