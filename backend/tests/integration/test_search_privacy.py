"""检索只使用当前可见的资料，查询、核验证据和审计日志均需脱敏。"""
import json

from pydantic import SecretStr
from sqlalchemy import select

from app.db.models import Product, ProductTag, Project, QueryCache, SearchLog
from app.services.ai.client import AiCallError, FakeAiClient
from app.services.nas import NasPermissionDenied
from test_hybrid_search import published_search, search


def test_project_withdrawn_during_inference_is_not_a_result_or_click_target(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    model = state.ai.client()
    original = model.search_chat
    withdrawn = []

    def withdraw(task, data):
        if task == "query":
            with state.database.session() as session:
                project = session.scalar(select(Project).where(Project.project_code == "P001"))
                assert project.project_name == "项目" and project.status == "active"
                withdrawn.append(project.id)
                project.status = "voided"
        return original(task, data)

    monkeypatch.setattr(model, "search_chat", withdraw)
    result = search(flow, "项目", include_candidates=True)
    assert withdrawn and not result["projects"] and not result["project_candidate_codes"]
    assert not result["products"] and not result["candidate_codes"]
    with state.database.session() as session:
        log = session.get(SearchLog, result["search_id"])
        assert not log.targets["project"] and not log.targets["product"]


def test_cjk_adjacent_codes_and_credentials_are_hidden_in_queries_evidence_and_logs(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    model = state.ai.client()
    chat, embed = model.search_chat, model.embed
    captured = []

    def observe_chat(task, data):
        captured.append((task, data))
        return chat(task, data)

    def observe_vector(text, batch_id):
        captured.append(("embed", text))
        return embed(text, batch_id)

    monkeypatch.setattr(model, "search_chat", observe_chat)
    monkeypatch.setattr(model, "embed", observe_vector)
    with state.database.session() as session:
        item = session.scalar(select(Product).where(Product.display_name == "陶瓷红杯"))
        item.free_text = "参考H953-478的包装，配色见sk-candidateSecret的描述。"

    mixed = search(flow, "陶瓷 找P001-002的背包，找P999-003的商品，看看sk-querySecret的配色 Authorization: Bearer shortDemoKey")
    simple = search(flow, "陶瓷")
    assert {task for task, _ in captured} >= {"query", "embed", "rank"}
    assert any(row["name"] == "陶瓷红杯" for row in simple["products"])
    # 只有原始查询涉及编号。商品卡片本身带有可见编号，故只对传输数据与解释进行断言。
    observed = [captured, mixed["groups"], mixed["conditions"]]
    with state.database.session() as session:
        for result in (mixed, simple):
            log = session.get(SearchLog, result["search_id"])
            observed.extend([log.query, log.parsed, log.warnings])
        observed.extend(session.scalars(select(QueryCache.conditions)))
    raw = json.dumps(observed, ensure_ascii=False).casefold()
    for private in ("p001", "-002", "p999", "-003", "h953", "-478", "candidatesecret", "querysecret", "shortdemokey"):
        assert private not in raw


def test_quick_logs_scrub_primary_and_dedicated_credentials_before_splitting(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    # 两个短值都不符合通用密钥正则，必须从已启用的凭据来源读取并脱敏。
    monkeypatch.setenv("NASWB_RERANK_API_KEY", "sortsecret")
    settings = state.settings.ai
    monkeypatch.setattr(settings, "search", settings.search.model_copy(update={"rerank_credential": "environment"}))
    monkeypatch.setattr(settings, "api_key_enc", SecretStr(state.cipher.encrypt("primarysecret")))
    result = search(flow, "陶瓷 primarysecret sortsecret", mode="quick")
    assert not result["usage"]
    with state.database.session() as session:
        log = session.get(SearchLog, result["search_id"])
        assert "陶瓷" in log.query and "陶瓷" in log.parsed["keywords"]
        recorded = json.dumps([log.query, log.parsed]).casefold()
        assert "primarysecret" not in recorded and "sortsecret" not in recorded


def test_hidden_category_cannot_change_the_offline_interpretation(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    login = state.auth.context(flow.cookies["one"], "测试")
    fs = state.auth.pool.get(login.session_id)
    raw = fs._open_raw

    def restricted(path, mode):
        if path.endswith("陶瓷红杯.jpg"):
            raise NasPermissionDenied("单图无读取权限")
        return raw(path, mode)

    def offline(*args, **kwargs):
        raise AiCallError("模拟离线")

    monkeypatch.setattr(fs, "_open_raw", restricted)
    monkeypatch.setattr(FakeAiClient, "search_chat", offline)
    monkeypatch.setattr(FakeAiClient, "embed", offline)
    before = search(flow, "红特制船舵")
    with state.database.session() as session:
        product = session.scalar(select(Product).where(Product.display_name == "陶瓷红杯"))
        code = product.product_code
        tag = session.scalar(select(ProductTag).where(ProductTag.product_id == product.id, ProductTag.field_key == "category"))
        tag.value = "特制船舵"
    assert not search(flow, code)["products"]
    after = search(flow, "红特制船舵")
    # 无权品类不应把未知词拆成红色和主体，也不能据此返回其他可见的同色商品。
    for key in ("groups", "conditions", "products", "candidate_codes"):
        assert before[key] == after[key]


def test_set_evidence_is_withdrawn_if_member_permission_changes_during_verification(published_search, monkeypatch):
    flow = published_search
    state = flow.client.app.state
    login = state.auth.context(flow.cookies["one"], "测试")
    fs = state.auth.pool.get(login.session_id)
    raw = fs._open_raw
    revoked = False
    ranks = 0

    def restricted(path, mode):
        if revoked and path.endswith("陶瓷红杯.jpg"):
            raise NasPermissionDenied("模型核验期间撤销成员主图权限")
        return raw(path, mode)

    def scripted(task, data):
        nonlocal revoked, ranks
        if task == "query":
            return json.dumps({"groups": [{"id": 1, "must": [
                {"id": 1, "field": "kind", "span": "套装"},
                {"id": 2, "target": "member1", "field": "material", "span": "陶瓷"},
            ]}]})
        assert task == "rank" and len(data["candidates"]) == 1
        rows = list(data["candidates"][0]["evidence"].values())
        owner = next(m for m, key, value in rows if m and key == "name" and value == "陶瓷红杯")
        material = next(i for i, (m, key, text) in enumerate(rows, 1) if m == owner and key == "material" and "陶瓷" in text)
        kind = rows.index([0, "kind", "套装"]) + 1
        ranks += 1
        revoked = ranks == 2
        return json.dumps({"checks": [{"index": 1, "group": 1, "decision": "pass",
                                      "support": [[1, kind], [2, material]]}], "order": [1]})

    monkeypatch.setattr(fs, "_open_raw", restricted)
    monkeypatch.setattr(state.ai.client(), "search_chat", scripted)
    first = search(flow, "含陶瓷的套装", include_candidates=True)
    assert [row["name"] for row in first["products"]] == ["商务礼盒"]
    second = search(flow, "含陶瓷的套装", include_candidates=True)
    assert revoked and second["permission_filtered"]
    for key in ("products", "candidate_codes", "keyword_candidate_codes", "vector_candidate_codes",
                "verification_candidate_codes"):
        assert not second[key]
    with state.database.session() as session:
        assert not session.get(SearchLog, second["search_id"]).targets["product"]
