"""正式上传后用隔离 SQLite 扩充重复款，检查权限、分档、翻页、稳定性和统计口径。"""
import pytest
from sqlalchemy import func, select

from app.db.models import Product, ProductTag, SearchLog, UsageSearch, utcnow
from app.services.nas import NasPermissionDenied
from app.services.search.pages import band
from app.services.usage import CST
from test_hybrid_search import published_search, search


@pytest.mark.parametrize("score,level", [(29, None), (30, 30), (49, 30), (50, 50), (69, 50), (70, 70),
                                          (89, 70), (90, 90), (99, 90), (100, 90)])
def test_thresholds(score, level):
    assert band(score) == level


def seed(flow, count=69):
    with flow.client.app.state.database.session() as session:
        template = session.scalar(select(Product).filter_by(display_name="陶瓷红杯"))
        for i in range(count):
            row = Product(project_id=template.project_id, file_id=template.file_id, product_code=f"X-{i:03d}",
                          display_name=f"折叠凳{i:03d}", archive_rel_path=template.archive_rel_path,
                          kind="item", ingested_at=utcnow())
            session.add(row)
            session.flush()
            for key, value in [("category", "折叠凳"), ("color", "绿色" if i < count - 1 else ""),
                               ("style", "复古" if i == count - 2 else "简约")]:
                if value:
                    session.add(ProductTag(product_id=row.id, field_key=key, value=value, terms=[value],
                                           source="manual", confirmation_status="confirmed_value"))


def page(flow, result, threshold=30, offset=0, who="one"):
    return flow.call(who, "POST", "/api/search/page",
        dict(snapshot=result["snapshot"], threshold=threshold, offset=offset, limit=100))


def test_over_sixty_rows_paged_rescored_reauthorized_and_counted_once(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    seed(flow)
    request = dict(query="绿色的折叠凳", intent_id="a" * 32)
    first = search(flow, **request)
    assert first["tiers"] == {"90": 68, "70": 0, "50": 1, "30": 0}
    assert first["has_more"] and len(first["products"]) == 20 and first["total"] == 68
    assert first["weights"] == {"category": 65, "color": 35}
    assert page(flow, first, who="other").status_code == 409
    with monkeypatch.context() as m:
        def reject(*args, **kwargs):
            pytest.fail("分页调用了 AI 或向量检索")
        m.setattr(state.ai, "client", reject)
        m.setattr(state.search.store, "top", reject)
        next_page = page(flow, first, 90, 20).json()
        assert not next_page["usage"] and len(next_page["products"]) == 48 and not next_page["has_more"]
        extra = page(flow, first, 50, 68).json()
        assert extra["total"] == 69 and not extra["usage"] and len(extra["products"]) == 1
        ordered = first["products"] + next_page["products"] + extra["products"]
        assert [p["product_code"] for p in ordered] == [f"X-{i:03d}" for i in range(69)]
        assert all(p["score"] == 100 for p in ordered[:-1]) and ordered[-1]["score"] == 65
    latest = ordered[-1]
    click = dict(search_id=first["search_id"], kind="product", id=latest["id"])
    assert flow.call("one", "POST", "/api/search/click", click).status_code == 204
    with state.database.session() as session:
        logged = session.get(SearchLog, first["search_id"]).parsed["v21"]
        assert logged["expanded"] == [90, 50] and logged["shown"] == 69
    adjusted = search(flow, **request, focus=[dict(field="style", value="复古")])
    assert adjusted["weights"]["style"] == 50 and adjusted["products"][0]["product_code"] == "X-067"
    strict = search(flow, **request, focus=[dict(field="style", value="复古", required=True)])
    assert strict["total"] == 1 and strict["products"][0]["product_code"] == "X-067"
    reset = search(flow, **request)
    assert reset["products"] == first["products"] and reset["weights"] == first["weights"]
    assert not reset["usage"]
    with state.database.session() as session:
        assert session.scalar(select(func.count()).select_from(UsageSearch).filter_by(intent_id=request["intent_id"])) == 1
    day = utcnow().astimezone(CST).date().isoformat()
    endpoint = "/api/usage/dashboard/search"
    assert flow.call("one", "POST", endpoint, {"start": day, "end": day}).status_code == 403
    stats = flow.call("admin", "POST", endpoint, {"start": day, "end": day}).json()
    assert stats["searches"] == stats["manual"] == 1 and stats["fields"] == [{"name": "style", "count": 1}]
    assert stats["calls"] == sum(len(r["usage"]) for r in [first, adjusted, strict, reset])
    with state.database.session() as session:
        session.scalar(select(Product).filter_by(product_code="X-001")).status = "voided"
    assert page(flow, first).status_code == 409
    assert search(flow, **request)["total"] == 67


def test_suggestions_do_not_cross_acl_and_old_pages_expire(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    seed(flow, 3)
    path = "/api/search/suggestions"
    body = {"field": "category", "q": "折叠"}
    assert flow.call("one", "POST", path, body).json()["values"] == ["折叠凳"]
    assert flow.call("one", "POST", path, {"field": "company_name"}).status_code == 422
    data = search(flow, "折叠凳")
    login = state.auth.context(flow.cookies["one"], "测试")
    fs = state.auth.pool.get(login.session_id)
    raw = fs._open_raw

    def revoke(path, mode):
        if path.endswith("陶瓷红杯.jpg"):
            raise NasPermissionDenied("已撤权")
        return raw(path, mode)

    monkeypatch.setattr(fs, "_open_raw", revoke)
    assert flow.call("one", "POST", path, body).json()["values"] == []
    assert page(flow, data).status_code == 409
    assert search(flow, "折叠凳", include_candidates=True)["candidate_codes"] == []


def test_focus_conflicts_edits_and_security(published_search):
    flow = published_search
    seed(flow, 3)
    query = "绿色的折叠凳"
    data = search(flow, query)
    for focus in [[dict(field="color", value="红色")], [dict(field="style", required=True)],
                  [dict(field="color", value="sk-privateToken0001")], [dict(field="unknown")]]:
        response = flow.call("one", "POST", "/api/search", dict(query=query, focus=focus))
        assert response.status_code == 422
    group = data["groups"][0]
    rule = next(r for r in group["must"] if r["field"] == "color")
    red = search(flow, query, edits=[dict(group_id=group["id"], rule_id=rule["id"], value="红色")])
    assert all(p["tags"].get("color") != "绿色" for p in red["products"])
    assert red["terms"]["color"] == "红色"
    assert search(flow, query)["products"] == data["products"]
