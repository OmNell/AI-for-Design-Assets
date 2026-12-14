"""复现百炼检索返回顶层数组的情况，仅使用本地 HTTP 模拟。"""
from contextlib import closing
import json

import httpx
import pytest
from sqlalchemy import select

from app.config import AiConfig, AiSearchConfig
from app.db.models import AiCall
from app.services.ai.client import AiClient, AiResponseFormatError, collect_search_usage
from app.services.crypto import SecretCipher


def client_for(tmp_path, database, handler, *, text="qwen4-max"):
    cipher = SecretCipher(tmp_path / "key")
    config = AiConfig(base_url="https://provider.example/v1", api_key_enc=cipher.encrypt("test-key"),
                      model_text=text, model_vision="vision", model_embed="embed",
                      search=AiSearchConfig(review_model="qwen4-max"))
    return AiClient(config, database, cipher, httpx.MockTransport(handler))


def answer(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 13, "completion_tokens": 7}})


def test_qwen4_search_preserves_prompt_and_direct_answer_budgets(tmp_path, database):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        assert "response_format" not in body and "max_tokens" not in body
        assert body["enable_thinking"] is False and body["temperature"] == 0
        system, user = body["messages"]
        assert system["role"] == "system" and "JSON" in system["content"]
        assert json.loads(user["content"]) == {"query": "棋罐"}
        seen.append(body["max_completion_tokens"])
        return answer('{"fields":{"category":["棋罐"]}}' if len(seen) == 1 else '{"checks":[],"order":[]}')

    with closing(client_for(tmp_path, database, handler)) as client, collect_search_usage() as usage:
        for task in ("query", "rank", "review"):
            assert isinstance(json.loads(client.search_chat(task, {"query": "棋罐"})), dict)
    assert seen == [2048, 3072, 3072]
    assert len(usage) == 3 and all(call["success"] for call in usage)


@pytest.mark.parametrize(("task", "content"), [
    ("query", '[{"fields":{"category":["私有信息"]}}]'),
    ("rank", '[{"index":1,"decision":"pass"}]'),
    ("review", '{"checks":'),
])
def test_invalid_search_output_is_counted_once_and_never_repaired_or_logged(tmp_path, database, task, content):
    with closing(client_for(tmp_path, database, lambda request: answer(content))) as client:
        with collect_search_usage() as usage, pytest.raises(AiResponseFormatError, match="JSON 对象"):
            client.search_chat(task, {"query": "棋罐"})
    assert len(usage) == 1 and not usage[0]["success"]
    assert usage[0]["input_tokens"] == 13 and usage[0]["output_tokens"] == 7
    with database.session() as session:
        call = session.scalars(select(AiCall)).one()
        assert not call.success and call.total_tokens == 20
        assert call.error == "检索模型响应格式不兼容：需要 JSON 对象"


def test_search_connection_probe_rejects_array_without_affecting_other_probes(tmp_path, database):
    def handler(request):
        body = json.loads(request.content)
        if body["model"] == "embed":
            return httpx.Response(200, json={"model": "embed", "data": [{"embedding": [1, 0]}]})
        if body["model"] == "qwen4-max":
            assert "response_format" not in body and body["max_completion_tokens"] == 256
            return answer('[{"ok":true}]')
        return answer("好")

    with closing(client_for(tmp_path, database, handler, text="text")) as client:
        rows = client.test_models()
    assert [row["kind"] for row in rows if not row["success"]] == ["search_review"]
    assert "JSON 对象" in rows[-1]["error"]
