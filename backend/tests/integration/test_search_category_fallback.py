"""多值品类经过入库、权限过滤和离线评分后，仍能按通用品类词搜索。"""
import json

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.db.models import Product, ProductTag, SearchLog
from app.services.ai.client import AiCallError, AiResponseFormatError, FakeAiClient
from app.services.nas import NasPermissionDenied
from test_hybrid_search import search
from test_ingest import app_for, progress, start
from test_two_stage_review import Flow


@pytest.fixture
def offline_catalog(settings, tmp_path, monkeypatch):
    # 主商品名称不含查询词，配件、包装和赠品说明反而含有查询词。
    catalog = {
        "轻风": ("运动毛巾、浴巾", "深蓝色（品牌蓝）"),
        "远山": ("运动水杯、保温杯", "蓝色、白色、灰色"),
        "壁挂毛巾架": ("毛巾架", "蓝色"),
        "水杯包装盒": ("天地盖礼盒、水杯包装盒", "蓝色"),
        "礼盒": ("礼盒附赠毛巾", "蓝色"),
    }
    generate = FakeAiClient.generate

    def tag(self, image, fields, items=None, filename="", **kwargs):
        data = json.loads(generate(self, image, fields, items, filename, **kwargs))
        data["tags"] = {field["key"]: "" for field in fields}
        category, color = catalog[filename.removesuffix(".jpg")]
        data["tags"].update(category=category, color=color)
        data["free_text"] = ""
        return json.dumps(data, ensure_ascii=False)

    def offline(*args, **kwargs):
        raise AiCallError("模拟模型不可用")

    monkeypatch.setattr(FakeAiClient, "generate", tag)
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, [f"单品/{name}.jpg" for name in catalog])
        start(flow)
        assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        monkeypatch.setattr(FakeAiClient, "search_chat", offline)
        monkeypatch.setattr(FakeAiClient, "embed", offline)
        yield flow


def test_offline_compound_categories_preserve_subject_and_attributes(offline_catalog):
    for query, subject, name in (
        ("毛巾", "毛巾", "轻风"),
        ("水杯", "水杯", "远山"),
        ("浴巾", "浴巾", "轻风"),
        ("保温杯", "保温杯", "远山"),
        ("蓝色的毛巾", "毛巾", "轻风"),
        ("蓝毛巾", "毛巾", "轻风"),
        ("蓝色的水杯", "水杯", "远山"),
        ("毛巾架", "毛巾架", "壁挂毛巾架"),
    ):
        result = search(offline_catalog, query)
        assert result["degraded"] and result["verification_status"] == "local", query
        assert result["vector_candidates"] == 0
        required = result["groups"][0]["must"]
        assert [rule["span"] for rule in required if rule["field"] == "category"] == [subject], query
        assert [item["name"] for item in result["products"]] == [name], query
    assert search(offline_catalog, "红色的水杯")["products"] == []
    assert search(offline_catalog, "浅蓝色的毛巾")["products"] == []


def test_invalid_model_output_is_reported_without_leaking_content(offline_catalog, monkeypatch):
    state = offline_catalog.client.app.state

    def invalid_output(task, payload):
        assert task == "query" and "candidates" not in payload
        raise AiResponseFormatError("私有响应内容")

    monkeypatch.setattr(state.ai.client(), "search_chat", invalid_output)
    result = search(offline_catalog, "蓝色的毛巾")
    assert result["verification_status"] == "local"
    assert [p["name"] for p in result["products"]] == ["轻风"]
    assert any("查询条件未通过校验" in msg for msg in result["warnings"])
    assert result["products"][0]["score"] == 99
    assert all("核验" not in msg for msg in result["warnings"])
    assert "私有响应内容" not in json.dumps(result, ensure_ascii=False)
    with state.database.session() as session:
        assert session.get(SearchLog, result["search_id"]).warnings == result["warnings"]


def test_hidden_compound_category_cannot_change_offline_query(offline_catalog, monkeypatch):
    flow = offline_catalog
    state = flow.client.app.state
    login = state.auth.context(flow.cookies["one"], "测试")
    fs = state.auth.pool.get(login.session_id)
    open_raw = fs._open_raw

    def restricted(path, mode):
        if path.endswith("轻风.jpg"):
            raise NasPermissionDenied("模拟商品主图不可读")
        return open_raw(path, mode)

    monkeypatch.setattr(fs, "_open_raw", restricted)
    before = search(flow, "毛巾", include_candidates=True)
    # 仅剩可见配件，不能把配件升级成主体或带出无权读取的商品。
    assert [(p["name"], p["match_type"]) for p in before["products"]] == [("壁挂毛巾架", "related")]
    assert before["candidate_codes"] == [before["products"][0]["product_code"]]
    assert before["products"][0]["score"] < 75 and "轻风" not in json.dumps(before, ensure_ascii=False)
    assert [item["name"] for item in search(flow, "毛巾", actor="other")["products"]] == ["轻风"]
    # 改变无权读取的复合品类，不能影响当前账号对同一查询的理解和可见结果。
    with state.database.session() as session:
        tag = session.scalar(select(ProductTag).join(Product).where(
            Product.display_name == "轻风", ProductTag.field_key == "category"))
        tag.value = "户外雨伞、折叠伞"
        tag.terms = ["户外雨伞", "折叠伞"]
    after = search(flow, "毛巾", include_candidates=True)
    for field in ("groups", "conditions", "candidate_codes", "products", "tiers", "terms"):
        assert before[field] == after[field]
