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
def test_colloquial_subject_requires_verified_category_and_same_item_color(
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
    # 完全相同的向量保证同色干扰商品有机会进入末轮。
    monkeypatch.setattr(FakeAiClient, "embed", lambda *_: [1.0, 0.0])
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, [f"{'套装' if name == '随行礼盒' else '单品'}/{name}.jpg" for name in catalog])
        start(flow)
        assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        reviewed = set()
        accepted = {"清风"}

        def model(task, payload):
            if task == "query":
                return json.dumps({"groups": [{"id": 1, "must": [
                    {"id": 1, "field": "category", "span": subject},
                    {"id": 2, "field": "color", "span": "蓝色"},
                ]}], "fields": {"category": [subject, *aliases], "color": ["蓝色"]}})
            group, = payload["groups"]
            rules = {r["field"]: r["id"] for r in group["must"]}
            checks, order = [], []
            for candidate in payload["candidates"]:
                index = candidate["index"]
                facts = {key: (ref, value) for ref, (owner, key, value) in candidate["evidence"].items()
                         if not owner}
                name = facts["name"][1]
                reviewed.add(name)
                if name in accepted:
                    # 百炼已逐项引用证据并判定通过，但省略了 equivalent 标记。
                    checks.append({"decision": "pass", "index": index, "group": group["id"],
                                   "support": [[rules[k], facts[k][0]] for k in ("category", "color")]})
                    order.append(index)
                else:
                    checks.append({"decision": "conflict", "index": index})
            return json.dumps({"checks": checks, "order": order})

        monkeypatch.setattr(client.app.state.ai.client(), "search_chat", model)
        result = search(flow, query)
        assert not result["degraded"] and result["verification_status"] == "verified"
        assert [(p["name"], p["match_type"]) for p in result["products"]] == [
            ("清风", "direct"), ("随行礼盒", "containing_set")]
        item, box = result["products"]
        assert category in item["reason"] and "蓝色" in item["reason"]
        assert "清风" in box["reason"] and "夕阳" not in box["reason"]

        # 同一查询再次执行，故意让核验员误判同色异品和专用包装，两者都不能因此成为主体。
        reviewed.clear()
        accepted.update({"晨曦", "天地盖"})
        repeated = search(flow, query)
        assert {"清风", "晨曦", "天地盖"} <= reviewed
        assert [p["name"] for p in repeated["products"]] == ["清风", "随行礼盒"]

        # 只有查询理解扩展、没有末轮认可时，不可据此放行单品及其套装。
        accepted.clear()
        assert not search(flow, query)["products"]
