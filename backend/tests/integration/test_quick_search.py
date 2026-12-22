"""快速匹配的正式数据、SQLite 查询计划及 AI 隔离验收。"""
from __future__ import annotations

import httpx
import pytest
from sqlalchemy import event, func, select

from app.errors import AppError
from app.db.models import AiCall, CompanyIndustryMap, Product, ProductTag, Project, SearchLog
from app.services.ai.client import AiClient
from app.services.ingest import vectors
from app.services.nas import NasPermissionDenied, Region
from app.services.nas.factory import create_paths
from test_hybrid_search import assert_hit_main_files, published_search, search


@pytest.fixture
def assets(published_search):
    flow = published_search
    with flow.client.app.state.database.session() as session:
        project = session.scalar(select(Project))
        company = session.get(CompanyIndustryMap, project.company_id)
        company.aliases = ["酒坊别名"]
        products = {row.display_name: row for row in session.scalars(select(Product))}
        first = products["陶瓷红杯"]
        first.free_text = "适合长途旅行，带隔热护套。"
        changes = {
            "category": ("咖啡器具", ["咖啡器具"]),
            "material": ("瓷土、钢", ["白瓷", "AISI304"]),
            "size": ("250 mL", ["250", "mL"]),
        }
        for tag in session.scalars(select(ProductTag).where(ProductTag.product_id == first.id)):
            if tag.field_key in changes:
                tag.value, tag.terms = changes[tag.field_key]
                tag.confirmation_status = "confirmed_value"
            elif tag.field_key == "structure":
                tag.ai_value = "待核实暗扣"
                tag.value = "待核实暗扣"
                tag.terms = ["待核实暗扣"]
                tag.confirmation_status = "pending"
        second = products["磨砂雨伞"]
        second.display_name = "陶瓷红杯防护套"
        second.free_text = "适用于杯具展示。"
        codes = (project.project_code, first.product_code, second.product_code, project.company_name,
                 str(project.industry_id), str(project.company_id), project.project_name)
    return flow, codes


def quick(flow, term, **extra):
    result = search(flow, term, mode="quick", **extra)
    assert result["mode"] == "quick"
    assert not result["degraded"] and result["warnings"] == []
    assert result["usage"] == [] and result["vector_candidates"] == 0 and result["index_generation"] is None
    assert all(row["similarity"] is None for row in result["products"])
    return result


def test_search_intent_retries_failures_and_zero_results(published_search, monkeypatch):
    flow = published_search
    service = flow.client.app.state.search
    def totals():
        row = flow.call("one", "GET", "/api/usage/dashboard").json()["days"][-1]
        return (row["searches"], row["quick"], row["failed"], row["zero"])
    def fail(*_args):
        raise AppError("search_error", "检索暂不可用", 503)

    key = "a" * 32
    with monkeypatch.context() as patch:
        patch.setattr(service, "_quick_search", fail)
        for _ in range(2):
            response = flow.call("one", "POST", "/api/search", {"mode": "quick", "query": "P001", "intent_id": key})
            assert response.status_code == 503
        assert totals() == (1, 1, 1, 0)

    for _ in range(2):
        assert search(flow, "P001", mode="quick", intent_id=key)["projects"]
    assert totals() == (1, 1, 0, 0)
    assert not search(flow, "P999", mode="quick", intent_id="b" * 32)["projects"]
    assert totals() == (2, 2, 0, 1)
    with flow.client.app.state.database.session() as session:
        logs = session.scalars(select(SearchLog).filter_by(mode="quick").order_by(SearchLog.id)).all()
        assert [row.parsed["intent_id"] for row in logs[-3:]] == [key, key, "b" * 32]


def test_quick_indexes_and_actual_match_fields(assets):
    flow, (project_code, code, second, name, industry, company, project_name) = assets
    exact_hits = quick(flow, code.lower())["products"]
    assert exact_hits[0]["product_code"] == code
    assert_hit_main_files(flow, exact_hits)
    assert quick(flow, project_code)["projects"][0]["project_code"] == project_code
    assert quick(flow, project_name)["projects"][0]["reason"] == f"名称匹配：{project_name}"
    assert quick(flow, name)["projects"][0]["company_name"] == name
    assert quick(flow, "酒坊别名")["projects"][0]["reason"] == "企业匹配：酒坊别名"
    assert quick(flow, "酒坊别名 随便词")["projects"][0]["reason"].startswith("部分关键词匹配（1/2）")
    assert quick(flow, "酒坊别名 随便词")["projects"][0]["partial"]
    assert quick(flow, "酒业")["projects"][0]["reason"] == "行业匹配：酒业"
    assert quick(flow, "已中标")["projects"][0]["won"]
    items = quick(flow, "陶瓷红杯")["products"]
    assert [row["product_code"] for row in items[:2]] == [code, second]
    assert_hit_main_files(flow, items)
    assert items[0]["reason"] == "名称匹配：陶瓷红杯"
    checks = {"咖啡器具": "品类匹配", "白瓷": "材质匹配", "ＡＩＳＩ３０４": "材质匹配",
              "250": "尺寸匹配", "隔热护套": "自由描述匹配"}
    for token, reason in checks.items():
        item = quick(flow, token)["products"][0]
        assert item["product_code"] == code and item["reason"].startswith(reason), item
    assert quick(flow, "套装")["products"][0]["kind"] == "set"
    for term in ("待核实暗扣", "陶瓷红杯陶瓷茶具", "、。"):
        plain = quick(flow, term)
        assert not plain["products"] and not plain["projects"], plain
    with flow.client.app.state.database.engine.connect() as con:
        for table, key in (("products", "product_code"), ("projects", "project_code")):
            plan = con.exec_driver_sql(f"EXPLAIN QUERY PLAN SELECT id FROM {table} WHERE {key} COLLATE NOCASE = ?", ("p001",))
            assert any(f"ix_{table}_search_code" in row[-1] for row in plan)


def test_quick_product_code_and_keywords_share_coverage(assets):
    flow, (_, code, second, *_) = assets
    query = f"{code.lower()} 陶瓷红杯"
    hits = quick(flow, query)["products"]
    assert [row["product_code"] for row in hits[:2]] == [code, second]
    assert "编号匹配" in hits[0]["reason"] and "名称匹配" in hits[0]["reason"]
    assert "部分关键词" not in hits[0]["reason"] and "（1/2）" in hits[1]["reason"]
    assert not hits[0]["partial"] and hits[1]["partial"]
    partial = quick(flow, f"{code} 食物")["products"]
    assert [row["product_code"] for row in partial] == [code]
    assert "（1/2）" in partial[0]["reason"]
    assert not quick(flow, query, won=False)["products"]
    assert len(quick(flow, query, remove=[f"keyword:{code.lower()}"])["products"]) >= 2
    assert quick(flow, query, remove=["keyword:陶瓷红杯"])["exact"]
    assert {code, second} <= {row["product_code"] for row in quick(flow, code[:-1])["products"]}


def test_coverage_filters_and_stable_sort(assets):
    flow, (project_code, code, second, _, industry, company, _) = assets
    args = {"won": True, "industry": industry, "company": company}
    result = quick(flow, "陶瓷、白瓷", **args)
    assert result["conditions"]["keywords"] == ["陶瓷", "白瓷"]
    assert [row["product_code"] for row in result["products"][:2]] == [code, second]
    assert "材质匹配：白瓷" in result["products"][0]["reason"]
    assert result["products"][1]["reason"].startswith("部分关键词匹配（1/2）")
    for _ in range(2):
        assert [row["id"] for row in quick(flow, "陶瓷、白瓷", **args)["products"]] == [
            row["id"] for row in result["products"]]
    for mode in ("quick", "semantic"):
        assert search(flow, code, mode=mode, **args)["products"]
        for overrides in ({"won": False}, {"industry": "99999"}, {"company": "99999"}):
            options = {**args, **overrides}
            assert not search(flow, code, mode=mode, **options)["products"]
            assert not search(flow, project_code, mode=mode, **options)["projects"]
    assert not quick(flow, "白瓷", remove=["keyword:白瓷"])["products"]


def test_quick_has_no_ai_or_vector_dependency(assets, monkeypatch):
    flow, (_, code, *_) = assets
    app = flow.client.app
    service = app.state.search
    attempted = []
    def forbidden(*args, **kwargs):
        attempted.append("AI")
        raise AssertionError("快速匹配触发了 AI 或向量组件")
    assert not app.state.settings.ai.api_key_enc.get_secret_value()
    for owner, attrs in ((service, ("_understand", "_semantic_search")),
                         (app.state.ai, ("client",)), (app.state.ai.settings, ("_effective",)),
                         (AiClient, ("search_chat", "embed")), (vectors, ("formal_model", "dimension_for", "text_hash")),
                         (service.store, ("top", "backend")), (httpx.Client, ("stream",))):
        for name in attrs:
            monkeypatch.setattr(owner, name, forbidden)
    monkeypatch.setattr("app.services.search.channels.inputs_for", forbidden)
    with app.state.database.session() as session:
        before = session.scalar(select(func.count()).select_from(AiCall))
    statements = []
    def record(connection, cursor, statement, params, context, many):
        statements.append(statement.lower())
    event.listen(app.state.database.engine, "before_cursor_execute", record)
    try:
        quick(flow, code)
        result = quick(flow, "咖啡器具", include_candidates=True)
    finally:
        event.remove(app.state.database.engine, "before_cursor_execute", record)
    assert result["products"] and not attempted
    assert not any(name in statement for statement in statements
        for name in ("product_embeddings", "embedding_indexes", "query_cache", "ai_calls"))
    with app.state.database.session() as session:
        assert session.scalar(select(func.count()).select_from(AiCall)) == before
        record = session.get(SearchLog, result["search_id"])
        assert (record.mode, record.ai_usage, record.index_generation) == ("quick", [], None)
    report = flow.call("admin", "GET", "/api/admin/search-logs").json()
    assert report["items"][0]["mode"] == "quick"
    row = result["products"][0]
    for kind, identifier in (("product", row["id"]), ("project", row["project_id"])):
        body = {"search_id": result["search_id"], "kind": kind, "id": identifier}
        assert flow.call("one", "POST", "/api/search/click", body).status_code == 204


def test_exam_candidates_include_matches_beyond_the_visible_limit(assets, monkeypatch):
    flow, (project_code, first, second, *_) = assets
    baseline = quick(flow, "陶瓷红杯", limit=1)
    measured = quick(flow, "陶瓷红杯", limit=1, include_candidates=True)
    assert measured["products"] == baseline["products"]
    assert baseline["candidate_codes"] == [first]
    assert measured["candidate_codes"] == [first, second]
    assert measured["keyword_candidates"] == 2
    assert measured["keyword_candidate_codes"] == [first, second] and measured["vector_candidate_codes"] == []
    assert quick(flow, project_code, include_candidates=True)["project_candidate_codes"] == [project_code]

    auth = flow.client.app.state.auth
    fs = auth.pool.get(auth.context(flow.cookies["one"], "测试").session_id)
    raw = fs._open_raw

    def restricted(path, mode):
        if path.endswith("磨砂雨伞.jpg"):
            raise NasPermissionDenied("不允许读取候选商品的主图")
        return raw(path, mode)

    monkeypatch.setattr(fs, "_open_raw", restricted)
    measured = quick(flow, "陶瓷红杯", limit=1, include_candidates=True)
    assert measured["permission_filtered"]
    assert measured["candidate_codes"] == measured["keyword_candidate_codes"] == [first]



def test_project_candidates_are_measured_beyond_five_cards(published_search, monkeypatch):
    flow = published_search
    auth = flow.client.app.state.auth
    fs = auth.pool.get(auth.context(flow.cookies["final"], "测试").session_id)
    paths = create_paths(auth.config)
    codes = [f"P{index:03}" for index in range(101, 108)]
    with auth.database.session() as session:
        for code in codes:
            folder = f"{code}_试验企业_新春考卷"
            fs.mkdir(paths.join(Region.FORMAL, folder), recursive=True)
            session.add(Project(project_code=code, company_name="试验企业", project_name="新春考卷",
                                folder_name=folder, current_path=folder, won=True))

    reader = auth.pool.get(auth.context(flow.cookies["one"], "测试").session_id)
    original = reader.list

    def restricted(path):
        if codes[-1] in path:
            raise NasPermissionDenied("不允许查看最后一个候选")
        return original(path)

    monkeypatch.setattr(reader, "list", restricted)
    for mode in ("quick", "semantic"):
        result = search(flow, "新春考卷", mode=mode, include_candidates=True)
        assert [row["project_code"] for row in result["projects"]] == codes[:5]
        assert result["project_candidate_codes"] == codes[:6]
        assert result["permission_filtered"]



def test_quick_respects_file_acl_and_published_state(assets, monkeypatch):
    flow, (project_code, code, second, *_) = assets
    app = flow.client.app
    login = app.state.auth.context(flow.cookies["one"], "测试")
    fs = app.state.auth.pool.get(login.session_id)
    raw = fs._open_raw
    def restricted(path, mode):
        if path.endswith("陶瓷红杯.jpg"):
            raise NasPermissionDenied("模拟主图无读取权限")
        return raw(path, mode)
    monkeypatch.setattr(fs, "_open_raw", restricted)
    result = quick(flow, "陶瓷红杯")
    assert result["permission_filtered"]
    assert [item["product_code"] for item in result["products"]] == [second]
    with app.state.database.session() as session:
        session.scalar(select(Product).where(Product.product_code == second)).status = "voided"
    assert not quick(flow, second)["products"]
    with app.state.database.session() as session:
        session.scalar(select(Project).where(Project.project_code == project_code)).status = "ingesting"
    assert not quick(flow, project_code)["projects"]
    assert not quick(flow, "陶瓷红杯")["products"]


def test_login_invalid_mode_and_empty_catalog(published_search):
    flow = published_search
    no_cookie = flow.client.__class__(flow.client.app)
    try:
        assert no_cookie.post("/api/search", json={"query": "茶杯", "mode": "quick"}).status_code == 401
    finally:
        no_cookie.close()
    assert flow.call("one", "POST", "/api/search", {"query": "茶杯", "mode": "automatic"}).status_code == 422
    with flow.client.app.state.database.session() as session:
        session.scalar(select(Project)).status = "voided"
    for mode in ("quick", "semantic"):
        found = search(flow, "没有的商品", mode=mode)
        assert found["mode"] == mode and found["products"] == [] and found["projects"] == []
    legacy = search(flow, "没有的商品")
    assert legacy["mode"] == "semantic"


def test_migration_preserves_original_searches_and_clicks(tmp_path):
    from alembic import command
    from alembic.config import Config
    from app.db.database import BACKEND_DIR, Database

    db = Database(tmp_path)
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    with db.engine.begin() as con:
        con.exec_driver_sql("BEGIN IMMEDIATE")
        config.attributes["connection"] = con
        command.upgrade(config, "0021_pre_descriptions")
        con.exec_driver_sql("""
            INSERT INTO users (id, created_at, updated_at, username, roles, enabled)
            VALUES (2, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '测试', '[]', 1)
        """)
        con.exec_driver_sql("""
            INSERT INTO search_logs (id, ts, user_id, query, parsed, result_count, duration_ms, index_generation, ai_usage, warnings, targets)
            VALUES (7, CURRENT_TIMESTAMP, 2, '历史茶杯', '{}', 1, 30, 8, '[{"kind":"search_rank"}]', '[]', '{"product":[9]}')
        """)
        con.exec_driver_sql("""
            INSERT INTO search_clicks (id, search_id, user_id, ts, target_kind, target_id)
            VALUES (10, 7, 2, CURRENT_TIMESTAMP, 'product', 9)
        """)
    db.migrate()
    with db.engine.connect() as con:
        assert con.exec_driver_sql("SELECT id, query, index_generation, mode, json_extract(ai_usage, '$[0].kind') FROM search_logs").one() == (
            7, "历史茶杯", 8, "semantic", "search_rank")
        assert con.exec_driver_sql("SELECT id, search_id, target_id FROM search_clicks").one() == (10, 7, 9)
        assert not con.exec_driver_sql("PRAGMA foreign_key_check").all()
    db.close()
