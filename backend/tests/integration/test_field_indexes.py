"""独立字段索引从批准入库、增量维护到受控切换。"""
import threading

from sqlalchemy import func, select

from app.db.models import FieldVector, Product, ProductEmbedding, ProductFieldEmbedding as Link, SearchRevision
from app.services.ai.client import AiCallError
from app.services.ingest import vectors
from app.services.search.field_index import active_generation, field_matches
from test_hybrid_search import published_search, publish_followup

BASE = "/api/admin/field-indexes"


def status(flow):
    response = flow.call("admin", "GET", BASE)
    assert response.status_code == 200, response.text
    return response.json()


def build(flow):
    response = flow.call("admin", "POST", BASE, {"requests_per_second": 20})
    assert response.status_code == 202, response.text
    assert flow.client.app.state.jobs.wait_idle(12)
    return status(flow)["indexes"][-1]


def change(flow, action, generation=1, expected=200):
    response = flow.call("admin", "POST", f"{BASE}/{generation}/{action}", {})
    assert response.status_code == expected, response.text
    return response.json()


def test_field_build_reuse_switch_rollback_and_publish(published_search):
    flow = published_search
    state = flow.client.app.state
    assert flow.call("one", "GET", BASE).status_code == 403
    assert flow.call("one", "POST", BASE, {}).status_code == 403
    assert flow.call("admin", "POST", BASE, {"requests_per_second": 100}).status_code == 422
    estimate = status(flow)
    assert estimate["indexes"] == [] and estimate["fields"] >= estimate["products"] == 3
    assert 0 < estimate["estimated_calls"] <= estimate["fields"]
    with state.database.session() as session:
        initial = session.get(SearchRevision, 1).revision
        model = vectors.formal_model(state.ai, session)
        assert active_generation(session, model) is None
    candidate = build(flow)
    assert candidate["verified"] and candidate["ready"] == estimate["fields"]
    with state.database.session() as session:
        assert session.get(SearchRevision, 1).revision == initial
    assert candidate["calls"] == estimate["estimated_calls"] == candidate["input_tokens"]
    assert flow.call("one", "POST", BASE + "/1/switch", {}).status_code == 403
    change(flow, "switch")
    with state.database.session() as session:
        assert session.get(SearchRevision, 1).revision > initial
        assert active_generation(session, model) == 1
        link = session.scalar(select(Link).where(Link.field_key == "display_name"))
        row = session.get(FieldVector, link.vector_id)
        import numpy as np
        raw = np.frombuffer(row.embedding, dtype="<f4")
        query = {"display_name": raw}
        digest = session.get(ProductEmbedding, model.key(link.product_id)).text_hash
        scores, coverage = field_matches(session, model, row.dimension, {link.product_id: digest}, query)
        assert coverage == "ready" and scores == {link.product_id: {"display_name": 1.0}}
        assert field_matches(session, model, row.dimension, {link.product_id: "new"}, query) == ({}, "partial")
    second = build(flow)
    assert second["verified"] and second["calls"] == 0
    change(flow, "switch", 2)
    change(flow, "rollback")
    publish_followup(flow)
    fields = status(flow)
    assert fields["products"] == 4 and all(index["verified"] for index in fields["indexes"])
    change(flow, "disable")
    with state.database.session() as session:
        assert active_generation(session, model) is None
        assert session.scalar(select(func.count()).select_from(ProductEmbedding)) == 4
    change(flow, "rollback")
    with state.database.session() as session:
        before = session.get(SearchRevision, 1).revision
    assert flow.call("admin", "POST", "/api/admin/vector-indexes", {"name": "next-embed"}).status_code == 202
    assert state.jobs.wait_idle(8)
    with state.database.session() as session:
        assert session.get(SearchRevision, 1).revision == before
    assert flow.call("admin", "POST", "/api/admin/vector-indexes/2/switch", {}).status_code == 200
    assert status(flow)["indexes"] == []


def test_field_pause_failure_resume_and_hash_gate(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    client = state.ai.client()
    original = client.embed
    entered, release = threading.Event(), threading.Event()
    seen = []

    def embed(text, batch):
        seen.append(text)
        if len(seen) == 1:
            entered.set()
            assert release.wait(5)
        if len(seen) == 2:
            raise AiCallError("测试中断，不应泄露")
        return original(text, batch)

    monkeypatch.setattr(client, "embed", embed)
    assert flow.call("admin", "POST", BASE, {"requests_per_second": 20}).status_code == 202
    assert entered.wait(3)
    assert change(flow, "pause")["indexes"][0]["paused"]
    release.set()
    assert state.jobs.wait_idle(6)
    change(flow, "switch", expected=409)
    change(flow, "resume")
    assert state.jobs.wait_idle(12)
    candidate = status(flow)["indexes"][0]
    assert candidate["failures"] > 0 and "测试中断" not in candidate["error"]
    change(flow, "switch", expected=409)
    before = len(seen)
    change(flow, "retry")
    assert state.jobs.wait_idle(6)
    assert len(seen) == before + 1 and seen[0] not in seen[1:]
    assert status(flow)["indexes"][0]["verified"]
    with state.database.session() as session:
        session.scalar(select(Link)).text_hash = "stale"
    change(flow, "switch", expected=409)
    change(flow, "retry")
    assert state.jobs.wait_idle(6)
    with state.database.session() as session:
        session.scalar(select(FieldVector)).embedding = b"broken"
    change(flow, "switch", expected=409)
    change(flow, "retry")
    assert state.jobs.wait_idle(6)
    change(flow, "switch")


def test_reviewed_retag_only_generates_changed_fields_void_restore_reuses(published_search, monkeypatch):
    from app.db.models import Project
    from test_postop_execution import approve, create, state as operation_state, submit

    flow = published_search
    app = flow.client.app
    build(flow)
    change(flow, "switch")
    with app.state.database.session() as session:
        project = session.scalar(select(Project))
        product = session.scalar(select(Product).where(Product.kind == "item"))
        old = {row.field_key: row.vector_id for row in session.scalars(select(Link).where(Link.product_id == product.id))}
    client = app.state.ai.client()
    original = client.embed
    seen = []

    def record(text, batch):
        seen.append(text)
        return original(text, batch)

    monkeypatch.setattr(client, "embed", record)
    params = {"products": [{"id": product.id, "name": "便携登山杯", "free_text": "轻巧耐磨"}]}
    batch = create(flow, project, "retag", params)
    submit(flow, batch, params)
    assert not seen
    approve(flow)
    assert app.state.jobs.wait_idle(10)
    assert operation_state(flow, batch)["status"] == "已入库"
    assert len(seen) == 3 and "商品名称：便携登山杯" in seen and "商品描述：轻巧耐磨" in seen
    with app.state.database.session() as session:
        fresh = {row.field_key: row.vector_id for row in session.scalars(select(Link).where(Link.product_id == product.id))}
        assert all(fresh[key] == value for key, value in old.items() if key not in ("display_name", "free_text"))
    seen.clear()
    for action, expected in (("void", 0), ("restore", 3)):
        params = {"project": True, "reason": "索引核验"}
        batch = create(flow, project, action, params)
        submit(flow, batch, params)
        approve(flow)
        assert app.state.jobs.wait_idle(10)
        assert operation_state(flow, batch)["status"] == "已入库"
        assert status(flow)["indexes"][0]["products_ready"] == expected
        with app.state.database.session() as session:
            assert session.scalar(select(func.count(func.distinct(Link.product_id)))) == expected
    assert not seen and status(flow)["indexes"][0]["verified"]


def test_unconfirmed_unknown_or_private_values_never_become_fields(published_search):
    from app.services.search.field_index import manifest_fields
    from app.services.search.field_index_jobs import _redactor

    app = published_search.client.app
    data = {"project": {"project_code": "P001", "company_id": None, "company_name": "甲公司",
                        "project_name": "内部项目", "archive_review": {"actors": {"reviewer": "张三"}}},
            "products": [{"id": 1, "display_name": "P001 甲公司 张三 内部项目 运动杯",
                          "free_text": "账号：sensitive 超轻 https://nas.example.com/secret password=12345"}],
            "tags": [{"product_id": 1, "field_key": key, "value": value, "confirmation_status": category}
                     for key, value, category in (("category", "水杯", "confirmed_value"),
                                                  ("usage_scene", "户外运动", "confirmed_value"),
                                                  ("style", "未知", "confirmed_value"),
                                                  ("material", "无法判断", "confirmed_value"),
                                                  ("color", "蓝色", "pending"))]}
    with app.state.database.session() as session:
        groups = manifest_fields(app.state.ai, session, data, _redactor(app.state.ai, session))
        assert groups[1].texts == {"display_name": "商品名称：运动杯", "free_text": "商品描述：超轻",
                                   "category": "商品主体品类：水杯", "usage_scene": "使用场景：户外运动"}
