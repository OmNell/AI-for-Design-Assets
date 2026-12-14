"""口语品类与已确认标签不完全相同时，仍须同时核验商品身份和颜色。"""
import json

from fastapi.testclient import TestClient
import pytest

from app.services.ai.client import FakeAiClient
from test_hybrid_search import search
from test_ingest import app_for, progress, start
from test_two_stage_review import Flow


@pytest.mark.parametrize(("subject", "aliases", "category"), [
    pytest.param("杯子", ["水杯", "保温杯"], "运动水杯、保温杯", id="cup"),
    pytest.param("椅子", ["折叠椅", "休闲椅"], "折叠椅、休闲椅", id="chair"),
    pytest.param("音响", ["音箱", "蓝牙音箱"], "蓝牙音箱、便携音箱", id="speaker"),
])
def test_colloquial_subject_requires_structured_category_and_same_item_color(
        settings, tmp_path, monkeypatch, subject, aliases, category):
    query = f"蓝色的{subject}"
    catalog = {
        "清风": (category, "蓝色、白色、灰色"),
        "夕阳": (category, "红色"),
        "晨曦": ("运动毛巾、浴巾", "蓝色"),
        "天地盖": (f"礼品外盒、{aliases[0]}包装盒", "蓝色"),
        "随行礼盒": ("户外礼品套装", "灰色"),
    }
    generate = FakeAiClient.generate

    def tag(self, image, fields, items=None, filename="", **kwargs):
        data = json.loads(generate(self, image, fields, items, filename, **kwargs))
        label, color = catalog[filename.removesuffix(".jpg")]
        data["tags"] = {field["key"]: "" for field in fields}
        data["tags"].update(category=label, color=color)
        data["free_text"] = ""
        return json.dumps(data, ensure_ascii=False)

    monkeypatch.setattr(FakeAiClient, "generate", tag)
    # 完全相同的向量保证同色干扰商品也参与本地评分。
    monkeypatch.setattr(FakeAiClient, "embed", lambda *_: [1.0, 0.0])
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, [f"{'套装' if name == '随行礼盒' else '单品'}/{name}.jpg" for name in catalog])
        start(flow)
        assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        queries = []

        def model(task, payload):
            assert task == "query" and "candidates" not in payload
            queries.append(payload["query"])
            # 故意混入干扰类别，模型不能凭扩展词授予商品资格。
            return json.dumps({"groups": [{"id": 1, "must": [
                {"id": 1, "field": "category", "span": subject},
                {"id": 2, "field": "color", "span": "蓝色"},
            ]}], "fields": {"category": [subject, *aliases, "运动毛巾", "天地盖礼盒"], "color": ["蓝色"]}})

        monkeypatch.setattr(client.app.state.ai.client(), "search_chat", model)
        result = search(flow, query, include_candidates=True)
        assert result["verification_status"] == "local" and result["degraded"]
        assert any("独立字段索引" in warning for warning in result["warnings"])
        item = result["products"][0]
        assert item["name"] == "清风" and item["match_type"] == "direct"
        assert category in item["reason"] and "蓝色" in item["reason"]
        if subject.endswith("子"):
            # 多个已确认的品类词支持口语词根，但商品名没有独立印证，不能授予满分。
            assert 90 <= item["score"] < 99
            _, box = result["products"]
            assert (box["name"], box["match_type"]) == ("随行礼盒", "containing_set")
            assert box["score"] < item["score"]
            assert "清风" in box["reason"] and "夕阳" not in box["reason"]
        else:
            # 只有模型扩展词与部分词根呼应时，只能作为弱线索，不能继续带出套装。
            assert 30 <= item["score"] <= 49 and item["caps"]
            assert len(result["products"]) == 1
        assert set(result["candidate_codes"]) == {p["product_code"] for p in result["products"]}
        assert len(result["candidate_codes"]) == sum(result["tiers"].values())
        for _ in range(19):
            repeated = search(flow, query, include_candidates=True)
            for field in ("products", "tiers", "candidate_codes", "weights", "groups"):
                assert result[field] == repeated[field]
        assert queries == [query]
        hard = search(flow, query, focus=[{"field": "category", "required": True}])
        assert not hard["products"]  # 与人工严格条件不同，普通排序可以接纳证据尚不完整的相关结果。
