"""使用本地 HTTP 模拟验证搜索专用模型、时限、计量和异常响应。"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import time

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.config import AiConfig, AiSearchConfig, load_settings
from app.db.models import AiCall
from app.services.ai.client import AiCallError, AiClient, FakeAiClient, _LIMITER, collect_search_usage
from app.services.ai.settings import AiSettingsService
from app.services.crypto import SecretCipher
from app.services.ingest.vectors import _model_identity


SORT_URL = "https://example.cn-beijing.maas.aliyuncs.com/compatible-api/v1"


@contextmanager
def search_client(tmp_path, database, handler, *, fake=False, **options):
    cipher = SecretCipher(tmp_path / "key")
    config = AiConfig(base_url="https://provider.example/compatible-mode/v1", model_vision="vision",
                      model_text="text", model_embed="embed", concurrency=1, api_key_enc=cipher.encrypt("test-primary"),
                      search=AiSearchConfig(**options))
    client = (FakeAiClient if fake else AiClient)(config, database, cipher, httpx.MockTransport(handler))
    try:
        yield client
    finally:
        client.close()


def reply(request):
    payload = json.loads(request.content)
    if request.url.path.endswith("/reranks"):
        return httpx.Response(200, json={"model": payload["model"], "results": [
            {"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}
        ], "usage": {"total_tokens": 42}})
    if request.url.path.endswith("/embeddings"):
        return httpx.Response(200, json={"model": payload["model"], "data": [{"embedding": [1, 0]}],
                                         "usage": {"total_tokens": 5}})
    return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 8, "completion_tokens": 4}})


def test_deployment_options_keep_legacy_models_and_embedding_identity(tmp_path: Path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("ai:\n  model_text: existing\n  model_embed: embed\n", encoding="utf-8")
    previous = load_settings(path).ai
    assert previous.search_query_model == previous.search_verify_model == "existing"
    assert not previous.search.rerank_enabled and not previous.search.review_model
    monkeypatch.setenv("NASWB_AI__SEARCH__QUERY_MODEL", "parser")
    monkeypatch.setenv("NASWB_AI__SEARCH__RERANK_ENABLED", "true")
    monkeypatch.setenv("NASWB_AI__SEARCH__RERANK_BASE_URL", SORT_URL)
    monkeypatch.setenv("NASWB_AI__SEARCH__RERANK_CREDENTIAL", "environment")
    monkeypatch.setenv("NASWB_RERANK_API_KEY", "test-rerank-key")
    config = load_settings(path).ai
    assert config.search_query_model == "parser" and config.search_verify_model == "existing"
    assert config.search.rerank_env_secret() == "test-rerank-key"
    assert _model_identity(config, False) == _model_identity(previous, False)
    assert "test-rerank-key" not in config.model_dump_json()
    assert AiSettingsService._public(config) == AiSettingsService._public(previous)
    assert AiConfig.model_validate(config.model_dump()).search in {config.search}


@pytest.mark.parametrize("url", [
    "", SORT_URL.replace("https:", "http:"), SORT_URL + "/reranks", SORT_URL + "?key=secret",
    SORT_URL.replace(".maas.", ".maas.attacker."), SORT_URL.replace("example.", "user:pass@example."),
])
def test_reject_untrusted_rerank_destination(url):
    with pytest.raises(ValidationError):
        AiSearchConfig(rerank_enabled=True, rerank_base_url=url)


def test_search_model_selection_usage_and_independent_credentials(tmp_path, database, monkeypatch):
    seen = []
    monkeypatch.setenv("NASWB_RERANK_API_KEY", "test-rerank-key")

    def handler(request):
        payload = json.loads(request.content)
        seen.append(payload["model"])
        if request.url.path.endswith("/reranks"):
            assert str(request.url) == SORT_URL + "/reranks"
            assert request.headers["Authorization"] == "Bearer test-rerank-key"
            assert payload["return_documents"] is False and payload["top_n"] == 2
            assert payload["query"] == "蓝色方块" and payload["documents"] == ["白色圆形", "蓝色方块"]
            assert "instruct" in payload and "messages" not in payload
        else:
            assert request.url.host == "provider.example"
            assert request.headers["Authorization"] == "Bearer test-primary"
        return reply(request)

    with search_client(tmp_path, database, handler, query_model="parser", verify_model="verifier",
                       review_model="reviewer", rerank_enabled=True, rerank_base_url=SORT_URL,
                       rerank_credential="environment") as client:
        query = {"query": "蓝色方块"}
        with collect_search_usage(client.config.search.timeout_s) as usage:
            assert client.search_chat("query", query) == "{}"
            assert client.embed(query["query"], None) == [1, 0]
            assert client.rerank_available and client.review_available
            assert client.search_rerank(query["query"], ["白色圆形", "蓝色方块"]) == [2, 1]
            assert client.search_chat("rank", query) == "{}"
            assert client.search_chat("review", query) == "{}"
            assert not client.rerank_available and not client.review_available
            with pytest.raises(AiCallError):
                client.search_chat("review", query)
        assert client.rerank_available and client.review_available
    assert seen == ["parser", "embed", "qwen3.7-text-rerank", "verifier", "reviewer"]
    assert [row["kind"] for row in usage] == ["search_query", "embed", "search_rerank", "search_rank", "search_review"]
    assert [row["input_tokens"] for row in usage] == [8, 5, 42, 8, 8]
    with database.session() as session:
        calls = list(session.scalars(select(AiCall).order_by(AiCall.id)))
        assert all(row.success for row in calls)
        assert calls[2].prompt_tokens == calls[2].total_tokens == 42 and calls[2].completion_tokens == 0


@pytest.mark.parametrize("fake", [True, False])
def test_default_or_fake_clients_never_contact_optional_models(tmp_path, database, fake):
    extra = {"rerank_enabled": True, "rerank_base_url": SORT_URL, "review_model": "large"} if fake else {}
    with search_client(tmp_path, database, lambda request: pytest.fail("未授权外发"), fake=fake, **extra) as client:
        assert not client.rerank_available and not client.review_available
        with pytest.raises(AiCallError):
            client.search_rerank("查询", ["商品"])


def test_dedicated_key_missing_never_falls_back_to_primary(tmp_path, database, monkeypatch):
    monkeypatch.delenv("NASWB_RERANK_API_KEY", raising=False)
    with search_client(tmp_path, database, lambda request: pytest.fail("不应代用原密钥"), rerank_enabled=True,
                       rerank_base_url=SORT_URL, rerank_credential="environment") as client:
        with pytest.raises(AiCallError, match="凭据"):
            client.search_rerank("查询", ["商品"])


@pytest.mark.parametrize(("index", "score"), [(0, 0.8), (True, 0.8), (2, 0.8), (-1, 0.8), (1, None), (1, False)])
def test_rerank_invalid_response_not_counted_as_success(tmp_path, database, index, score):
    def handler(request):
        assert request.headers["Authorization"] == "Bearer test-primary"
        return httpx.Response(200, json={"results": [
            {"index": 0, "relevance_score": 0.9}, {"index": index, "relevance_score": score}
        ], "usage": {"total_tokens": 30}})

    with search_client(tmp_path, database, handler, rerank_enabled=True, rerank_base_url=SORT_URL) as client:
        with collect_search_usage() as usage, pytest.raises(AiCallError, match="无效"):
            client.search_rerank("查询", ["甲", "乙"])
        assert len(usage) == 1 and not usage[0]["success"] and usage[0]["input_tokens"] == 30


def test_test_models_probes_configured_roles_once(tmp_path, database):
    with search_client(tmp_path, database, reply, query_model="parser", verify_model="parser",
                       review_model="reviewer", rerank_enabled=True, rerank_base_url=SORT_URL) as client:
        rows = client.test_models()
    assert [row["kind"] for row in rows] == ["vision", "text", "embed", "search_query", "search_review", "search_rerank"]
    assert all(row["success"] for row in rows)


def test_search_budget_includes_queue_and_expired_calls_never_start(tmp_path, database):
    with search_client(tmp_path, database, lambda request: pytest.fail("预算耗尽后禁止再调用模型")) as client:
        with collect_search_usage(0.05) as usage:
            with _LIMITER.slot(), pytest.raises(AiCallError, match="名额超时"):
                client.search_chat("query", {"query": "测试"})
            with pytest.raises(AiCallError, match="预算已耗尽"):
                client.embed("测试", None)
            with pytest.raises(AiCallError, match="预算已耗尽"):
                client.search_chat("rank", {"query": "测试"})
        assert not usage


def test_search_deadline_cancels_response_avoids_retries_and_resets(tmp_path, database):
    async def slow(request):
        if request.url.path.endswith("/embeddings"):
            return reply(request)
        await asyncio.sleep(3)
        pytest.fail("请求未及时取消")

    with search_client(tmp_path, database, slow, review_model="large",
                       rerank_enabled=True, rerank_base_url=SORT_URL) as client:
        start = time.monotonic()
        with collect_search_usage(0.15) as usage:
            assert not client.rerank_available and not client.review_available
            with pytest.raises(AiCallError, match="超时"):
                client.search_chat("query", {"query": "测试"})
            with pytest.raises(AiCallError, match="预算已耗尽"):
                client.embed("测试", None)
        assert time.monotonic() - start < 2
        assert len(usage) == 1 and not usage[0]["success"]
        with collect_search_usage() as other:
            assert client.embed("测试", None) == [1, 0]
            assert len(other) == 1 and other[0]["success"] and len(usage) == 1


@pytest.mark.parametrize("model", ["qwen3.7-plus", "qwen3.8-flash", "qwen4-max", "other-model"])
def test_search_requests_json_for_compatible_models_only(tmp_path, database, model):
    def handler(request):
        body = json.loads(request.content)
        assert body["model"] == model
        if model == "other-model":
            assert "enable_thinking" not in body and "response_format" not in body
        elif model == "qwen4-max":
            assert "response_format" not in body and body["enable_thinking"] is False
        else:
            assert body["response_format"] == {"type": "json_object"} and body["enable_thinking"] is False
            assert "JSON" in body["messages"][0]["content"]
        return reply(request)

    with search_client(tmp_path, database, handler, query_model=model, verify_model=model) as client:
        for task in ("query", "rank"):
            assert client.search_chat(task, {"query": "蓝色方块"}) == "{}"


def test_search_failures_do_not_retry_or_store_provider_messages(tmp_path, database):
    requests = []

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(503, json={"error": {"message": "private-data"}, "usage": {"total_tokens": 16}})

    with search_client(tmp_path, database, handler, rerank_enabled=True, rerank_base_url=SORT_URL) as client:
        with collect_search_usage() as usage:
            with pytest.raises(AiCallError, match="503"):
                client.embed("测试", None)
            with pytest.raises(AiCallError, match="503"):
                client.search_rerank("测试", ["a"])
            with pytest.raises(AiCallError, match="503"):
                client.search_chat("rank", {"query": "测试"})
        assert len(requests) == len(usage) == 3
        assert all(not row["success"] for row in usage) and usage[1]["input_tokens"] == 16
    with database.session() as session:
        assert all(row.error == "AI接口返回HTTP 503" for row in session.scalars(select(AiCall)))


def test_search_has_six_unique_queries_independent_of_legacy_group_setting(tmp_path, database):
    for enabled in (True, False):
        with search_client(tmp_path, database, reply, supplement_group_vector=enabled) as client:
            with collect_search_usage() as usage:
                assert not client.group_vector_available
                client.embed("黄色笔盒或蓝色桌布", None)
                assert client.group_vector_available
                client.embed("黄色笔盒或蓝色桌布", None)
                for value in ("蓝色桌布", "黄色笔盒", "桌布", "黄色", "蓝色"):
                    client.embed(value, None)
                assert not client.group_vector_available
                with pytest.raises(AiCallError, match="补充查询向量"):
                    client.embed("额外请求", None)
                assert len(usage) == 6


def test_category_check_uses_verifier_once_within_remaining_budget(tmp_path, database):
    seen = []

    def handler(request):
        payload = json.loads(request.content)
        seen.append(payload["model"])
        assert "subtype" in payload["messages"][0]["content"]
        return reply(request)

    pairs = {"pairs": [{"index": 1, "requested": "音响", "actual": "蓝牙音箱"}]}
    with search_client(tmp_path, database, handler, verify_model="verifier") as client:
        with collect_search_usage(1):
            assert not client.category_check_available
        with collect_search_usage() as usage:
            assert client.category_check_available and client.search_chat("category", pairs) == "{}"
            assert not client.category_check_available
            with pytest.raises(AiCallError):
                client.search_chat("category", pairs)
        assert seen == ["verifier"] and [row["kind"] for row in usage] == ["search_category"]

    with search_client(tmp_path, database, handler, review_model="reviewer") as client:
        assert client.review_available and not client.category_check_available
    with search_client(tmp_path, database, handler, fake=True) as client:
        assert not client.category_check_available


@pytest.mark.parametrize("slow_stage", ["query", "embed"])
def test_slow_recall_cannot_consume_verification_budget(tmp_path, database, slow_stage):
    async def handler(request):
        if json.loads(request.content)["model"] == slow_stage:
            await asyncio.sleep(5)
            pytest.fail("慢请求没有及时取消")
        return reply(request)

    with search_client(tmp_path, database, handler, query_model="query", verify_model="rank") as client:
        with collect_search_usage(2.1) as usage:
            with pytest.raises(AiCallError, match="超时"):
                if slow_stage == "query":
                    client.search_chat("query", {"query": "含蓝色杯子的套装"})
                else:
                    client.embed("含蓝色杯子的套装", None)
            assert client.search_chat("rank", {"query": "含蓝色杯子的套装"}) == "{}"
        assert [row["success"] for row in usage] == [False, True]
        assert usage[-1]["kind"] == "search_rank"
