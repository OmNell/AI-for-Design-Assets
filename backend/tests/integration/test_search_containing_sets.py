"""普通品类检索按真实成员关系带出套装，保留原有的筛选、权限和点击边界。"""
import json

import pytest
from sqlalchemy import select

from app.db.models import Product, ProductRelation, SearchLog
from app.services.ai.client import AiCallError, FakeAiClient
from app.services.nas import NasPermissionDenied
from test_hybrid_search import published_search, search


@pytest.fixture(autouse=True)
def known_tags(monkeypatch):
    # 走正式上传、双审和向量入库。套装本身没有水杯关键词，其颜色与杯子明确不同。
    catalog = {
        "陶瓷红杯.jpg": ("运动水杯、保温杯", "中国红"),
        "磨砂雨伞.jpg": ("雨伞", "蓝色"),
        "商务礼盒.jpg": ("运动礼品套装", "蓝色"),
    }
    generate = FakeAiClient.generate

    def tag(self, image, fields, items=None, filename="", **kwargs):
        data = json.loads(generate(self, image, fields, items, filename, **kwargs))
        category, color = catalog[filename]
        data["tags"] = {field["key"]: "" for field in fields}
        data["tags"].update(category=category, color=color)
        data["free_text"] = ""
        return json.dumps(data, ensure_ascii=False)

    monkeypatch.setattr(FakeAiClient, "generate", tag)


def names(result):
    return [p["name"] for p in result["products"]]


def test_verified_member_brings_its_set_even_when_set_color_differs(published_search):
    flow = published_search
    assert names(search(flow, "水杯")) == ["陶瓷红杯", "商务礼盒"]
    found = search(flow, "红色的水杯", include_candidates=True)
    item, box = found["products"]
    assert (item["name"], item["match_type"]) == ("陶瓷红杯", "direct")
    assert (box["name"], box["match_type"]) == ("商务礼盒", "containing_set")
    assert item["name"] in box["reason"] and box["tags"]["color"] == "蓝色"
    assert found["candidate_codes"].count(box["product_code"]) == 1
    assert box["product_code"] not in found["keyword_candidate_codes"] + found["vector_candidate_codes"]
    assert names(search(flow, "蓝色水杯")) == []  # 不能拿雨伞或套装的颜色证明杯子是蓝色。
    click = {"search_id": found["search_id"], "kind": "product", "id": box["id"]}
    assert flow.call("one", "POST", "/api/search/click", click).status_code == 204
    assert flow.call("other", "POST", "/api/search/click", click).status_code == 404
    limited = search(flow, "红色的水杯", limit=1)
    assert names(limited) == ["陶瓷红杯"]
    assert flow.call("one", "POST", "/api/search/click", {**click, "search_id": limited["search_id"]}).status_code == 404


def test_explicit_constraints_and_attribute_only_queries_do_not_expand(published_search):
    flow = published_search
    for query in ("红色", "红色水杯，不要套装", "只要水杯单品"):
        assert names(search(flow, query)) == ["陶瓷红杯"], query
    assert names(search(flow, "红色水杯", remove=["category"])) == ["陶瓷红杯"]
    assert names(search(flow, "水杯", mode="quick")) == ["陶瓷红杯"]
    code = search(flow, "水杯")["products"][0]["product_code"]
    assert names(search(flow, code)) == ["陶瓷红杯"]
    assert names(search(flow, f"{code} 水杯")) == ["陶瓷红杯"]
    assert names(search(flow, "水杯", won=False)) == []


def test_two_matching_members_return_one_set_and_inactive_link_cannot_expand(published_search, monkeypatch):
    flow = published_search
    found = search(flow, "红色水杯或蓝色雨伞")
    assert set(names(found)[:2]) == {"陶瓷红杯", "磨砂雨伞"}
    assert names(found)[2:] == ["商务礼盒"]
    direct = search(flow, "运动礼品套装或水杯")
    assert sorted(names(direct)) == sorted(["商务礼盒", "陶瓷红杯"])
    assert all(row["match_type"] == "direct" for row in direct["products"])
    state = flow.client.app.state
    model = state.ai.client()
    chat = model.search_chat

    def deactivate(task, data):
        answer = chat(task, data)
        if task == "rank":
            with state.database.session() as session:
                cup = session.scalar(select(Product).filter_by(display_name="陶瓷红杯"))
                session.scalar(select(ProductRelation).filter_by(item_product_id=cup.id)).status = "inactive"
        return answer

    monkeypatch.setattr(model, "search_chat", deactivate)
    assert names(search(flow, "水杯")) == ["陶瓷红杯"]
    monkeypatch.setattr(model, "search_chat", chat)
    assert names(search(flow, "水杯")) == ["陶瓷红杯"]
    assert names(search(flow, "雨伞")) == ["磨砂雨伞", "商务礼盒"]


def test_locally_verified_member_still_brings_its_confirmed_set(published_search, monkeypatch):
    def offline(*args):
        raise AiCallError("模拟核验模型离线")

    monkeypatch.setattr(FakeAiClient, "search_chat", offline)
    found = search(published_search, "红色水杯")
    assert found["verification_status"] == "local"
    assert names(found) == ["陶瓷红杯", "商务礼盒"]
    assert names(search(published_search, "蓝色水杯")) == []


@pytest.mark.parametrize("revoked_name", ["陶瓷红杯", "商务礼盒"])
def test_member_and_set_access_rechecked_after_rank(published_search, monkeypatch, revoked_name):
    flow = published_search
    state = flow.client.app.state
    login = state.auth.context(flow.cookies["one"], "测试")
    fs = state.auth.pool.get(login.session_id)
    open_raw = fs._open_raw
    client = state.ai.client()
    chat = client.search_chat
    revoked = False

    def restricted(path, mode):
        if revoked and path.endswith(f"{revoked_name}.jpg"):
            raise NasPermissionDenied("核验期间撤销主图访问权限")
        return open_raw(path, mode)

    def revoke(task, payload):
        nonlocal revoked
        answer = chat(task, payload)
        if task == "rank":
            revoked = True
        return answer

    monkeypatch.setattr(fs, "_open_raw", restricted)
    monkeypatch.setattr(client, "search_chat", revoke)
    result = search(flow, "红色水杯", include_candidates=True)
    assert revoked and result["permission_filtered"]
    assert names(result) == ([] if revoked_name == "陶瓷红杯" else ["陶瓷红杯"])
    assert revoked_name not in json.dumps(result, ensure_ascii=False)
    with state.database.session() as session:
        box = session.scalar(select(Product).filter_by(display_name="商务礼盒"))
        assert box.product_code not in result["candidate_codes"]
        assert box.id not in session.get(SearchLog, result["search_id"]).targets["product"]


def test_explicit_member_scope_uses_one_item_even_when_offline(published_search, monkeypatch):
    flow = published_search
    assert names(search(flow, "包含红色水杯的套装")) == ["商务礼盒"]

    def offline(*args):
        raise AiCallError("模拟断开模型")

    monkeypatch.setattr(FakeAiClient, "search_chat", offline)
    assert names(search(flow, "含红色水杯的套装")) == ["商务礼盒"]
    assert names(search(flow, "含蓝色水杯的套装")) == []


def test_permission_revoked_during_final_assembly_hides_member_evidence(published_search, monkeypatch):
    from app.services.search import SearchService

    flow = published_search
    state = flow.client.app.state
    login = state.auth.context(flow.cookies["one"], "测试")
    fs = state.auth.pool.get(login.session_id)
    original, assemble = fs._open_raw, SearchService._hits

    def restricted(path, mode):
        if path.endswith("陶瓷红杯.jpg"):
            raise NasPermissionDenied("最后组装时成员权限撤销")
        return original(path, mode)

    def revoke(*args, **kwargs):
        monkeypatch.setattr(fs, "_open_raw", restricted)
        return assemble(*args, **kwargs)

    monkeypatch.setattr(SearchService, "_hits", revoke)
    result = search(flow, "含水杯的套装", include_candidates=True)
    assert result["permission_filtered"] and not result["products"]
    assert not result["verification_counts"]
    assert not result["candidate_codes"] and not result["verification_candidate_codes"]
    with state.database.session() as session:
        assert not session.get(SearchLog, result["search_id"]).targets["product"]


def test_catalog_subject_goes_straight_to_verification_and_related_never_expands(published_search, monkeypatch):
    from app.db.models import ProductTag

    flow = published_search
    state = flow.client.app.state
    with state.database.session() as session:
        row = session.scalar(select(ProductTag).join(Product).where(
            Product.display_name == "陶瓷红杯", ProductTag.field_key == "category"))
        row.value = "水杯包装盒"
    calls = []

    def verify(task, payload):
        calls.append(task)
        assert task == "rank"
        assert payload["groups"][0]["must"][0]["span"] == "水杯包装盒"
        checks, order = [], []
        for candidate in payload["candidates"]:
            index = candidate["index"]
            ref = next((k for k, row in candidate["evidence"].items()
                        if row == [0, "category", "水杯包装盒"]), None)
            if ref:
                checks.append({"index": index, "decision": "pass", "group": 1, "support": [[1, ref]]})
                order.append(index)
            else:
                checks.append({"index": index, "decision": "conflict"})
        return json.dumps({"checks": checks, "order": order})

    monkeypatch.setattr(state.ai.client(), "search_chat", verify)
    result = search(flow, "水杯包装盒")
    assert calls == ["rank"] and not result["degraded"]
    assert names(result) == ["陶瓷红杯", "商务礼盒"]

    def related(task, payload):
        if task == "query":
            return json.dumps({"groups": [{"id": 1, "must": [{"id": 1, "field": "category", "span": "水杯"}]}]})
        assert payload["related_group"] == 1
        checks, order = [], []
        for candidate in payload["candidates"]:
            index = candidate["index"]
            refs = payload["related_refs"].get(index)
            if refs:
                checks.append({"index": index, "decision": "related", "relation": "packaging",
                               "group": 1, "support": [[1, refs[0]]]})
                order.append(index)
            else:
                checks.append({"index": index, "decision": "conflict"})
        return json.dumps({"checks": checks, "order": order})

    monkeypatch.setattr(state.ai.client(), "search_chat", related)
    result = search(flow, "水杯")
    assert result["verification_counts"]["related"] == 1
    assert [(p["match_type"], p["name"]) for p in result["products"]] == [("related", "陶瓷红杯")]
