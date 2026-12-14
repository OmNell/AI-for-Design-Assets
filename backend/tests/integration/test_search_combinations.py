"""商品名不含检索词、向量完全相同时，依靠已确认资料判定商品与属性的归属。"""
import json

from fastapi.testclient import TestClient
import pytest

from app.services.ai.client import AiCallError, FakeAiClient
from test_hybrid_search import search
from test_ingest import app_for, progress, start
from test_two_stage_review import Flow


CATALOG = {
    "轻旅": ("背包", "红色"),
    "花火": ("背包", "中国红"),
    "远行": ("背包", "黑色"),
    "山野": ("背包", ""),
    "晴空": ("雨伞", "红色"),
    "夜雨": ("雨伞", "黑色"),
    "花结": ("背包挂件", "红色"),
    "星辰": ("护照夹", "红色"),
}
RED_PACKS = {"轻旅", "花火"}
PACKS = RED_PACKS | {"远行", "山野"}
ALL_RED = RED_PACKS | {"晴空", "花结", "星辰"}


@pytest.fixture
def catalog(settings, tmp_path, monkeypatch):
    generate = FakeAiClient.generate

    def tag(self, image, fields, items=None, filename="", **kwargs):
        response = json.loads(generate(self, image, fields, items, filename, **kwargs))
        category, color = CATALOG[filename.removesuffix(".jpg")]
        response["tags"] = {field["key"]: "" for field in fields}
        response["tags"].update(category=category, color=color)
        response["free_text"] = ""
        return json.dumps(response, ensure_ascii=False)

    monkeypatch.setattr(FakeAiClient, "generate", tag)
    monkeypatch.setattr(FakeAiClient, "embed", lambda *_: [1.0, 0.0, 0.0])
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, [f"单品/{name}.jpg" for name in CATALOG])
        start(flow)
        assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        yield flow


def names(result):
    return {item["name"] for item in result["products"]}


def test_disjunction_preserves_pairings_and_edits_only_one_group(catalog):
    query = "红色背包或黑色雨伞"
    result = search(catalog, query, include_candidates=True)
    assert names(result) == RED_PACKS | {"夜雨"}
    assert result["vector_candidates"] > 0
    shown = {item["product_code"] for item in result["products"]}
    assert result["verification_candidate_codes"] is None
    assert shown <= set(result["candidate_codes"]) and result["threshold"] == 90
    assert result["tiers"] == {"90": 3, "70": 0, "50": 1, "30": 0}
    expanded = catalog.call("one", "POST", "/api/search/page", {"snapshot": result["snapshot"], "threshold": 30})
    assert expanded.status_code == 200
    assert names(expanded.json()) == RED_PACKS | {"夜雨", "山野"}
    missing = expanded.json()["products"][-1]
    assert missing["name"] == "山野" and missing["score"] == 65 and missing["caps"]
    assert len(result["groups"]) == 2
    by_subject = {next(r["span"] for r in g["must"] if r["field"] == "category"): g for g in result["groups"]}
    assert set(by_subject) == {"背包", "雨伞"}
    group = by_subject["背包"]
    color = next(r for r in group["must"] if r["field"] == "color")
    assert color["span"] == "红色"

    # 仅放宽背包一组，另一组仍只接受黑色雨伞。再次原样搜索不应沿用手工改动。
    edited = search(catalog, query, remove=[f'rule:{group["id"]}:{color["id"]}'])
    assert names(edited) == PACKS | {"夜雨"}
    assert names(search(catalog, query)) == RED_PACKS | {"夜雨"}


def test_misplaced_subject_and_expansion_do_not_override_original_query(catalog, monkeypatch):
    model = catalog.client.app.state.ai.client()
    requests = []

    def misleading(task, data):
        assert task == "query" and "candidates" not in data
        requests.append(data["query"])
        if data["query"] == "红色的背包":
            return json.dumps({"fields": {"color": ["红色"], "material_name": ["背包"]},
                               "required_fields": ["color"]})
        return json.dumps({"fields": {"color": ["红色"], "category": ["背包", "雨伞", "背包挂件"]},
                           "required_fields": ["color", "category"]})

    monkeypatch.setattr(model, "search_chat", misleading)
    for query in ("红色的背包", "红色的背包", "红色背包"):
        result = search(catalog, query)
        assert names(result) == RED_PACKS
        if query == "红色背包":
            assert result["degraded"] and result["verification_status"] == "local"
        assert set(result["conditions"]["required_fields"]) == {"color", "category"}
        assert all("背包" in item["reason"] and item["tags"]["color"] in item["reason"]
                   for item in result["products"])
        assert sum(result["tiers"].values()) == 3  # 2 件红色背包和 1 件未标颜色的背包。
        assert len(result["groups"]) == 1
        assert {(rule["field"], rule["span"]) for rule in result["groups"][0]["must"]} == {
            ("category", "背包"), ("color", "红色"),
        }
    assert requests == ["红色的背包", "红色背包"]


def test_attribute_only_preference_and_manual_removal_have_distinct_scopes(catalog, monkeypatch):
    assert names(search(catalog, "红色")) == ALL_RED
    preferred = search(catalog, "背包，最好是红色")
    assert names(preferred) == PACKS
    assert {item["name"] for item in preferred["products"][:2]} == RED_PACKS

    embeddings = []

    def record(self, text, batch_id):
        embeddings.append(text)
        return [1.0, 0.0, 0.0]

    monkeypatch.setattr(FakeAiClient, "embed", record)
    query = "红色的背包"
    assert names(search(catalog, query)) == RED_PACKS
    embeddings.clear()
    assert names(search(catalog, query, remove=["color"])) == PACKS
    assert embeddings and all("背包" in text and "红" not in text for text in embeddings)
    assert names(search(catalog, query, remove=["category"])) == ALL_RED


def test_offline_local_evidence_handles_postposed_and_excluded_colors(catalog, monkeypatch):
    attempts = []

    def offline(self, task, data):
        attempts.append(task)
        raise AiCallError("模拟文本模型断开")

    def no_vector(self, text, batch_id):
        attempts.append("embed")
        raise AiCallError("模拟向量模型断开")

    monkeypatch.setattr(FakeAiClient, "search_chat", offline)
    monkeypatch.setattr(FakeAiClient, "embed", no_vector)
    for query, expected in (
        ("背包要红色", RED_PACKS),
        ("背包，红色", RED_PACKS),
        ("背包不要红色", {"远行"}),  # 中国红不符合排除条件。没有颜色资料也不能证明非红色。
        ("雨伞要红色", {"晴空"}),
        ("红色背包或黑色雨伞", RED_PACKS | {"夜雨"}),
    ):
        attempts.clear()
        result = search(catalog, query)
        assert set(attempts) == {"query", "embed"}
        assert result["degraded"] and result["verification_status"] == "local"
        assert names(result) == expected, query


def test_bailian_http_contract_and_confirmed_alias_without_remote_decisions(settings, tmp_path, monkeypatch):
    """实际走查询和向量的 HTTP 序列化；传输层只接触本地模拟应答。"""
    import httpx
    from pydantic import SecretStr
    from sqlalchemy import select
    from app.db.models import Product, ProductTag
    from app.services.ai.client import AiClient

    settings.ai.model_text = "qwen3.7-plus"
    settings.ai.model_embed = "example-embed"
    settings.ai.base_url = "https://example.invalid/v1"
    app = app_for(settings, tmp_path)
    query = "找小摆件，最好适合春节送客户"
    calls = []
    original = FakeAiClient.generate

    def tag(self, image, fields, items=None, filename="", **kwargs):
        response = json.loads(original(self, image, fields, items, filename, **kwargs))
        response["tags"] = {field["key"]: "" for field in fields}
        response["tags"].update(category="桌面装饰品" if filename.startswith("山水") else "台灯",
                                size="掌心大小", festival="春节")
        response["free_text"] = ""
        return json.dumps(response, ensure_ascii=False)

    def handler(request):
        data = json.loads(request.content)
        assert request.url.host == "example.invalid"
        if request.url.path.endswith("/embeddings"):
            calls.append(data["input"])
            assert data["input"] in {query, "小 摆件 春节 客户"}
            return httpx.Response(200, json={"model": data["model"], "data": [{"embedding": [1, 0]}]})
        assert data["response_format"] == {"type": "json_object"}
        user = json.loads(data["messages"][1]["content"])
        assert user["query"] == query
        assert "candidates" not in user
        assert all(name not in request.content.decode() for name in ("山水", "云朵", "不可信扩展词"))
        calls.append("query")
        answer = {"groups": [{"id": 1, "must": [
            {"id": 1, "field": "size", "span": "小"}, {"id": 2, "field": "category", "span": "摆件"}],
            "prefer": [{"id": 3, "field": "festival", "span": "春节"},
                       {"id": 4, "field": "audience", "span": "客户"}]}],
            "fields": {"category": ["摆件", "不可信扩展词", "台灯"]}}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    monkeypatch.setattr(FakeAiClient, "generate", tag)
    monkeypatch.setattr(FakeAiClient, "embed", lambda *_: [1.0, 0.0])
    with TestClient(app) as client:
        flow = Flow(client, ["单品/山水.jpg", "单品/云朵.jpg"])
        start(flow)
        assert app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        config = app.state.ai.settings.effective()
        config.api_key_enc = SecretStr(app.state.cipher.encrypt("mock-key"))
        http = AiClient(config, app.state.database, app.state.cipher, httpx.MockTransport(handler))
        try:
            monkeypatch.setattr(app.state.ai, "client", lambda *_: http)
            unverified = search(flow, query)
            assert calls == ["query", query, "小 摆件 春节 客户"]
            assert not unverified["products"]  # 不能只靠模型推断“装饰品”一定是摆件，更不能放行台灯。
            with app.state.database.session() as session:
                tag = session.scalar(select(ProductTag).join(Product).where(
                    Product.display_name == "山水", ProductTag.field_key == "category"))
                tag.value = "桌面装饰品、桌面摆件"
                tag.terms = ["桌面装饰品", "桌面摆件"]
            result = search(flow, query)
            assert names(result) == {"山水"} and result["verification_status"] == "local"
            assert 30 <= result["products"][0]["score"] < 99
            assert "掌心大小" in result["products"][0]["reason"] and "桌面装饰品" in result["products"][0]["reason"]
        finally:
            http.close()
