"""只用 MockTransport 和临时数据库，禁止向真实企业发消息。"""
from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import AiConfig
from app.db.models import AiCall
from app.services.ai.client import AiCallError, AiClient, FakeAiClient
from app.services.briefings import ai, dingtalk
from app.services.crypto import SecretCipher

_AUTH = {"client_id": "app-test", "client_secret": "secret-test"}
_SEND = dict(_AUTH, target_type="user", target_id="recipient-test", robot_code="bot-test",
             title="运营简报", text="## 运营简报\n\n请在工作台核对。")
_TOKEN = "token-private"
_HEADER = "x-acs-dingtalk-access-token"


@pytest.mark.parametrize("target", [None, "group", "user"])
def test_auth_only_or_one_message(target, caplog):
    requests = []

    def handler(request):
        assert request.method == "POST" and request.url.host == "api.dingtalk.com"
        assert request.url.scheme == "https" and not request.url.query
        requests.append(request)
        body = json.loads(request.content)
        if len(requests) == 1:
            assert request.url.path == "/v1.0/oauth2/accessToken" and _HEADER not in request.headers
            assert body == {"appKey": _AUTH["client_id"], "appSecret": _AUTH["client_secret"]}
            return httpx.Response(200, json={"accessToken": _TOKEN, "expireIn": 7200})
        assert request.headers[_HEADER] == _TOKEN
        assert body.pop("robotCode") == _SEND["robot_code"] and body.pop("msgKey") == "sampleMarkdown"
        assert json.loads(body.pop("msgParam")) == {"title": _SEND["title"], "text": _SEND["text"]}
        if target == "group":
            assert request.url.path == "/v1.0/robot/groupMessages/send"
            assert body == {"openConversationId": _SEND["target_id"]}
        else:
            assert request.url.path == "/v1.0/robot/oToMessages/batchSend"
            assert body == {"userIds": [_SEND["target_id"]]}
        return httpx.Response(200, json={"processQueryKey": "accepted"})

    transport = httpx.MockTransport(handler)
    with caplog.at_level("INFO"):
        if target is None:
            dingtalk.check(**_AUTH, transport=transport)
        else:
            dingtalk.send(**dict(_SEND, target_type=target), transport=transport)
    assert len(requests) == (1 if target is None else 2)
    assert all(value not in caplog.text for value in [_TOKEN, _SEND["target_id"], _AUTH["client_secret"]])


@pytest.mark.parametrize("phase,status,data,unknown", [
    ("auth", 302, {}, False), ("auth", 200, {}, False), ("auth", 200, {"accessToken": "a\nb"}, False),
    ("auth", 500, {}, False), ("auth", None, {}, False),
    ("send", 403, {}, False), ("send", 429, {}, False), ("send", 408, {}, True),
    ("send", 200, {"code": "Forbidden", "message": _TOKEN}, False),
    ("send", 200, {"invalidStaffIdList": [_TOKEN], "processQueryKey": "x"}, False),
    ("send", 200, {"filteredStaffIdList": [_TOKEN], "processQueryKey": "x"}, False),
    ("send", 200, {"flowControlledStaffIdList": [_TOKEN], "processQueryKey": "x"}, False),
    ("send", 500, {}, True), ("send", 200, {}, True), ("send", 200, [], True),
    ("send", 200, {"processQueryKey": " "}, True), ("send", None, {}, True),
])
def test_failure_or_uncertain_delivery_never_retried(phase, status, data, unknown):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.host == "api.dingtalk.com"
        if phase == "send" and len(requests) == 1:
            return httpx.Response(200, json={"accessToken": _TOKEN})
        if status is None:
            raise httpx.ReadTimeout(_TOKEN)
        return httpx.Response(status, json=data, headers={"Location": "https://invalid.example"})

    with pytest.raises(dingtalk.DingTalkError) as error:
        dingtalk.send(**_SEND, transport=httpx.MockTransport(handler))
    assert error.value.unknown is unknown
    assert _TOKEN not in str(error.value)
    assert len(requests) == (1 if phase == "auth" else 2)


@pytest.mark.parametrize("invalid", [{"client_secret": ""}, {"text": "文" * 1200}, {"title": " "},
                                     {"target_type": "url"}, {"target_id": "a b"},
                                     {"target_id": "https://invalid.example"}])
def test_invalid_configuration_stops_before_auth(invalid):
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected network request"))
    with pytest.raises(dingtalk.DingTalkError):
        dingtalk.send(**dict(_SEND, **invalid), transport=transport)


_DATA = {
    "kind": "weekly", "start": "2026-01-12", "end": "2026-01-18",
    "metrics": [{"key": "active", "label": "隐私标签", "value": 8, "previous": 6, "extra": "隐私明细"},
                {"key": "waiting", "value": 9}, {"key": "overdue", "value": 4},
                {"key": "zero", "value": 3, "previous": 6},
                {"key": "failed", "value": None}, {"key": "隐私指标", "value": 5}],
    "signals": ["隐私建议"], "sections": ["隐私项目"], "user": "隐私账号",
}


def _client(tmp_path, database, handler):
    cipher = SecretCipher(tmp_path / "key")
    config = AiConfig(base_url="https://provider.example/compatible-mode/v1", model_text="qwen3.6-plus",
                      api_key_enc=SecretStr(cipher.encrypt("sk-test")), retries=3)
    return AiClient(config, database, cipher, httpx.MockTransport(handler))


def _reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})


def test_ai_uses_only_aggregate_metrics_and_renders_local_verifiable_claims(tmp_path, database):
    def handler(request):
        assert request.url.path == "/compatible-mode/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer sk-test"
        body = json.loads(request.content)
        assert body["temperature"] == 0 and body["response_format"] == {"type": "json_object"}
        assert "隐私" not in json.dumps(body, ensure_ascii=False)
        data = json.loads(body["messages"][1]["content"])
        assert data["limit"] == 2
        assert {m["key"] for m in data["metrics"]} == {"active", "waiting", "overdue", "zero"}
        assert set(data["actions"]) == {"activity", "review", "search"}
        return _reply(json.dumps({"highlights": [{"metric": "overdue", "related": "waiting", "action": 0},
                                                 {"metric": "zero", "action": 0}]}))

    client = _client(tmp_path, database, handler)
    try:
        result = ai.summarize(client, _DATA, "standard")
    finally:
        client.close()
    assert result.splitlines() == [
        "生成时待审 9批，其中 4 批已逾期。建议核对待审批次的领取和处理进度。",
        "零结果检索从上期的 6次 降至 3次。建议抽查常用检索词的匹配效果。",
    ]
    with database.session() as session:
        call = session.scalars(select(AiCall)).one()
        assert call.kind == "briefing" and call.success and call.total_tokens == 15


def test_ai_rejects_unverified_advice_and_keeps_usage_without_retries(tmp_path, database):
    replies = [
        "", '{"highlights":[]}', '{"highlights":[{"metric":"active","action":0,"reason":"隐私示例99"}]}',
        '{"highlights":[{"metric":"active","action":-1}]}', '{"highlights":[{"metric":"failed","action":0}]}',
        '{"highlights":[{"metric":"zero","action":true}]}', '{"highlights":[{"metric":[],"action":0}]}',
        '{"highlights":[{"metric":"active","related":"zero","action":0}]}',
        '{"highlights":[{"metric":"active","action":0},{"metric":"active","action":1}]}',
        '{"highlights":[{"metric":"active","action":1,"action":0}]}',
    ]
    requested = []

    def handler(request):
        requested.append(request)
        return _reply(replies[len(requested) - 1])

    client = _client(tmp_path, database, handler)
    try:
        for _ in replies:
            with pytest.raises(AiCallError) as error:
                ai.summarize(client, _DATA, "standard")
            assert "隐私" not in str(error.value)
        for value in (float("nan"), True, None, "隐私"):
            with pytest.raises(AiCallError):
                ai.summarize(client, {"metrics": [{"key": "active", "value": value}]}, "short")
    finally:
        client.close()
    assert len(requested) == len(replies)
    with database.session() as session:
        calls = session.scalars(select(AiCall)).all()
        assert len(calls) == len(replies)
        assert all(not c.success and c.total_tokens == 15 and "隐私" not in c.error for c in calls)


def test_fake_briefing_respects_depth_without_network(tmp_path, database):
    client = FakeAiClient(AiConfig(), database, SecretCipher(tmp_path / "key"))
    try:
        for size, depth in enumerate(("short", "standard", "detailed"), 1):
            assert len(ai.summarize(client, _DATA, depth).splitlines()) == size
        client.config.model_text = "fail"
        with pytest.raises(AiCallError):
            ai.summarize(client, _DATA, "short")
    finally:
        client.close()


@pytest.mark.parametrize("response,unknown", [
    (httpx.ConnectError(_TOKEN), False), (httpx.WriteTimeout(_TOKEN), True),
    (httpx.Response(200, content=b"[]"), True), (httpx.Response(200, content=b"{" + b"x" * 70000), True),
    (httpx.Response(307, headers={"Location": "https://invalid.example"}), True),
])
def test_transport_error_or_redirect_is_never_replayed(response, unknown):
    def handler(request):
        assert request.url.host == "api.dingtalk.com"
        if request.url.path.endswith("accessToken"):
            return httpx.Response(200, json={"accessToken": _TOKEN})
        if isinstance(response, Exception):
            raise response
        return response

    with pytest.raises(dingtalk.DingTalkError) as error:
        dingtalk.send(**_SEND, transport=httpx.MockTransport(handler))
    assert error.value.unknown is unknown and _TOKEN not in str(error.value)


def test_ai_timeout_no_retry_or_secrets_in_usage_logs(tmp_path, database):
    def handler(request):
        raise httpx.ReadTimeout("sk-test")

    client = _client(tmp_path, database, handler)
    try:
        with pytest.raises(AiCallError, match="超时"):
            ai.summarize(client, _DATA, "short")
    finally:
        client.close()
    with database.session() as session:
        call = session.scalars(select(AiCall)).one()
        assert not call.success and "sk-test" not in call.error
