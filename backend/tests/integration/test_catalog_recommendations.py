"""补充套装候选、确认与正式检索。"""
import json

from sqlalchemy import select

from app.db.models import Product, ProductRelation, ProductTag, ReviewSnapshot
from test_postop_execution import approve, state
from app.services.ai.client import FakeAiClient
from app.tag_values import catalog_tag
from app.services.ai.parsing import parse_result
from app.services.ingest.vectors import _inputs
from app.services.search import SearchService, quick
from test_ai_pipeline import describe_all
from test_postop_drafts import formal, image_bytes, upload
from test_review import confirm_fields


def test_supplement_considers_catalog_and_batch_but_requires_human_review(formal, monkeypatch):
    flow, project_id = formal
    base = upload(flow, project_id, {"套装/新套装.jpg": image_bytes("pink"), "单品/新单品.jpg": image_bytes("yellow")})
    generate = FakeAiClient.generate
    seen = []

    def capture(self, *args, **kwargs):
        seen.extend(kwargs.get("items") or [])
        return generate(self, *args, **kwargs)

    monkeypatch.setattr(FakeAiClient, "generate", capture)
    describe_all(flow.client, base)
    assert flow.call("one", "POST", base + "/confirm").status_code == 200
    assert flow.client.app.state.jobs.wait_idle(8)
    old = flow.call("one", "GET", base + "/operation").json()["before"]["products"]
    existing = next(p for p in old if p["kind"] == "item")
    assert [item["index"] for item in seen] == [1, 2]
    assert all(set(item) == {"index", "name", "tags"} for item in seen)
    assert "旧杯" in seen[1]["name"] and seen[1]["tags"]["material"]
    assert existing["product_code"] not in json.dumps(seen, ensure_ascii=False)
    products = flow.call("one", "GET", base + "/products").json()["products"]
    group = next(p for p in products if p["kind"] == "set")
    item = next(p for p in products if p["kind"] == "item")
    assert group["recommended_existing_item_ids"] == [existing["id"]]
    assert group["relation_items"] == [{"batch_product_id": item["id"], "source": "ai"}]
    assert not group["relation_confirmed"]
    assignments = [{"id": p["id"], "existing_product_id": None} for p in products]
    saved = flow.call("one", "PUT", base + "/operation", {"params": {"products": assignments}})
    assert saved.status_code == 200, saved.text
    for p in products:
        confirm_fields(flow.client, base, p)
    response = flow.call("one", "PUT", f"{base}/products/{group['id']}/relations",
                         {"item_ids": [item["id"]], "confirm_kind": "confirmed_members"})
    assert response.status_code == 200, response.text
    original = next(p for p in old if p["kind"] == "set")
    reviewed = {str(original["id"]): [existing["id"]]}
    assert flow.call("one", "PUT", base + "/operation", {"params": {"relation_reviews": reviewed}}).status_code == 200
    blocked = flow.call("one", "POST", base + "/submit", {}).json()
    assert blocked["code"] == "relation_recheck_required"
    assert blocked["detail"] == {"batch_product_ids": [group["id"]]}
    accepted = {str(group["id"]): [existing["id"]]}
    saved = flow.call("one", "PUT", base + "/operation", {"params": {"batch_set_items": accepted}})
    assert saved.status_code == 200, saved.text
    response = flow.call("one", "POST", base + "/submit", {})
    assert response.status_code == 200, response.text
    with flow.client.app.state.database.session() as session:
        snapshot = session.scalar(select(ReviewSnapshot).where(ReviewSnapshot.batch_id == int(base.split("/")[-1])))
        assert snapshot.content["operation"]["params"]["batch_set_items"] == accepted
    batch_id = int(base.split("/")[-1])
    flow.base = f"/api/review/{batch_id}"
    summary, = flow.call("first", "GET", flow.base).json()["relations"]
    assert any(existing["product_code"] in name for name in summary["items"])
    assert len(summary["items"]) == 2 and summary["ai_count"] == 2
    approve(flow)
    assert flow.client.app.state.jobs.wait_idle(8)
    assert state(flow, batch_id)["status"] == "已入库"
    with flow.client.app.state.database.session() as session:
        new_set = session.scalar(select(Product).filter_by(display_name=group["display_name"]))
        members = session.scalars(select(ProductRelation.item_product_id).filter_by(set_product_id=new_set.id, status="active"))
        assert set(members) == set(session.scalars(select(Product.id).filter_by(kind="item", project_id=project_id)))


def test_unknown_words_removed_from_tags_and_legacy_index_inputs(formal):
    raw = "陶瓷、无法确定 / 胡桃木，无法判断"
    material = parse_result(json.dumps({"material": raw}), [{"key": "material", "label": "材质", "hint": ""}])["tags"]["material"]
    assert material["ai_value"] == raw and material["terms"] == ["陶瓷", "胡桃木"]
    assert material["value"] == "陶瓷、胡桃木"
    legacy = {"value": raw, "terms": ["陶瓷", "无法确定", "胡桃木"], "confirmation_status": "confirmed_value"}
    assert catalog_tag(legacy)["terms"] == ["陶瓷", "胡桃木"] and legacy["value"] == raw
    flow, pid = formal
    with flow.client.app.state.database.session() as session:
        item = session.scalar(select(Product).filter_by(project_id=pid, kind="item"))
        tag = session.scalar(select(ProductTag).filter_by(product_id=item.id, field_key="material"))
        tag.value, tag.terms = raw, ["陶瓷", "无法确定", "胡桃木", "无法判断"]
        session.flush()
        scope = select(Product).where(Product.id == item.id)
        for query in ("无法确定", "无法判断", "无法"):
            assert not session.scalars(quick.ranked_products(scope, query, [query])).all()
        assert session.scalars(quick.ranked_products(scope, "陶瓷", ["陶瓷"])).one() == item
        candidate = SearchService._candidates(session, {item.id: item})[item.id]
        assert candidate.tags["material"] == "陶瓷、胡桃木" and candidate.terms["material"] == material["terms"]
        text = _inputs({"tags": [vars(tag)], "products": [vars(item)]}, [])[item.id]
        assert "无法" not in text and "陶瓷、胡桃木" in text


def test_only_new_set_keeps_catalog_relation_separate_from_empty_batch(formal):
    flow, project_id = formal
    base = upload(flow, project_id, {"套装/大礼盒.jpg": image_bytes("pink")})
    describe_all(flow.client, base)
    assert flow.call("one", "POST", base + "/confirm").status_code == 200
    assert flow.client.app.state.jobs.wait_idle(8)
    group, = flow.call("one", "GET", base + "/products").json()["products"]
    assert group["relation_items"] == [] and "empty_relation" not in group["flags"]
    with flow.client.app.state.database.session() as session:
        old = session.scalar(select(Product).filter_by(project_id=project_id, kind="item"))
        assert group["recommended_existing_item_ids"] == [old.id]


def test_mixed_ai_material_stays_out_of_published_terms_vectors_and_search(settings, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_ingest import app_for, start, progress
    from test_two_stage_review import Flow

    generate, embed = FakeAiClient.generate, FakeAiClient.embed
    inputs = []

    def identify(self, *args, **kwargs):
        result = json.loads(generate(self, *args, **kwargs))
        result["tags"]["material"] = "陶瓷、无法确定"
        return json.dumps(result, ensure_ascii=False)

    def vector(self, text, *args, **kwargs):
        inputs.append(text)
        return embed(self, text, *args, **kwargs)

    monkeypatch.setattr(FakeAiClient, "generate", identify)
    monkeypatch.setattr(FakeAiClient, "embed", vector)
    with TestClient(app_for(settings, tmp_path)) as client:
        flow = Flow(client, ["单品/杯.jpg"])
        start(flow)
        assert client.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        with client.app.state.database.session() as session:
            tag = session.scalar(select(ProductTag).filter_by(field_key="material"))
            assert tag.value == "陶瓷" and tag.terms == ["陶瓷"] and tag.ai_value == "陶瓷、无法确定"
        assert any("陶瓷" in text for text in inputs) and all("无法确定" not in text for text in inputs)
        for keyword, count in (("陶瓷", 1), ("无法确定", 0)):
            response = flow.call("one", "POST", "/api/search", {"query": keyword, "mode": "quick"})
            assert response.status_code == 200 and len(response.json()["products"]) == count
