"""仅使用假传输与临时数据库的二创契约测试。"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from io import BytesIO
import json

import httpx
from PIL import Image
from pydantic import SecretStr, ValidationError
import pytest
from sqlalchemy import select

from app.config import AiConfig, RemixConfig
from app.db.models import AiCall
from app.services.ai.client import AiCallError, AiClient
from app.services.crypto import SecretCipher
from app.services.remix.ai import dialogue, run_loop, template_id
from app.services.remix.plan import confirmation_problem, merge_plan


EDIT = dict(reference_mode="edit", goal="磁带音箱配色改造", keep="保留磁带轮廓和按键布局",
            change="仅改外壳", color="红色与哑光银", avoid="不用金色")
INSPIRE = dict(reference_mode="inspire", goal="用声音保存记忆", change="外形重新设计")
ISSUE = {"field": "keep", "problem": "只提到金属装饰，遗漏按键布局", "fix": "补上按键布局"}


class Script:
    config = AiConfig(model_text="test-text", model_vision="test-vision")

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def remix_once(self, task, instruction, data, *, image, deadline, before_request):
        before_request()
        self.requests.append((task, deepcopy(data), image))
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)


def passed(plan, reference="原图"):
    return {"decision": "pass", "issues": [],
            "evidence": {k: reference if k == "reference_mode" else v for k, v in plan.items()}}


def prompt_text(plan):
    return "参照随附原图，" + "，".join(v for k, v in plan.items() if k != "reference_mode")


def loop(client, plan=EDIT, **config):
    return run_loop(client, RemixConfig(**config), plan=plan, facts={"product_name": "音箱", "price": "内部"},
                    observation="", on_step=lambda _: None, clean=lambda d: d)


def test_direct_pass_bound_to_confirmed_artifact_and_reference_mode():
    client = Script({"prompt": prompt_text(INSPIRE)}, passed(INSPIRE))
    ready = loop(client, INSPIRE)
    assert ready.status == "ready" and ready.revisions == 0 and ready.calls == 2
    tasks = [t for t, _, _ in client.requests]
    assert tasks == ["generate", "review"]
    assert "保持原轮廓" not in ready.candidate
    for _, request, _ in client.requests:
        assert request["fixed_plan"]["reference_mode"] == "inspire"
        assert request["source_facts"] == {"product_name": "音箱"}


def test_semantic_example_a_directed_revision_only():
    issues = [ISSUE] + [{"field": key, "problem": f"遗漏{EDIT[key]}", "fix": f"写明{EDIT[key]}"}
                        for key in ("change", "color", "avoid")]
    client = Script({"prompt": "红色搭配金属装饰。"}, {"decision": "revise", "issues": issues},
                    {"prompt": prompt_text(EDIT)}, passed(EDIT))
    ready = loop(client)
    assert ready.status == "ready" and ready.calls == 4 and ready.revisions == 1
    assert client.requests[2][1]["issues"] == issues
    assert all(s not in ready.candidate for s in ("增加旋钮", "礼盒", "改变机身"))


def test_semantic_example_b_does_not_import_silhouette_from_source():
    wrong = "保持原磁带轮廓不变。"
    correction = {"field": "reference_mode", "problem": wrong, "fix": "只参考保存记忆的创意"}
    client = Script({"prompt": wrong}, {"decision": "revise", "issues": [correction]},
                    {"prompt": prompt_text(INSPIRE)}, passed(INSPIRE))
    result = loop(client, INSPIRE)
    assert result.status == "ready" and "轮廓" not in result.candidate
    assert client.requests[2][1]["issues"] == [correction]


def test_conflict_and_needs_user():
    client = Script()
    conflict = {**EDIT, "keep": "轮廓完全不变", "change": "方形改成圆形"}
    result = loop(client, conflict)
    assert result.status == "needs_user" and result.calls == 0 and "形状" in result.issues[0]["problem"]
    assert confirmation_problem({**EDIT, "questions": "透明还是不透明？"})
    client = Script({"prompt": "红色外壳"}, {"decision": "needs_user", "issues": [ISSUE]})
    result = loop(client)
    assert result.status == "needs_user" and result.calls == 2 and result.issues == [ISSUE]


def test_final_candidate_reviewed_capped_at_two_revisions():
    client = Script(*[reply for i in range(3) for reply in (
        {"prompt": f"候选色彩{i}"}, {"decision": "revise", "issues": [ISSUE]})])
    result = loop(client)
    assert result.status == "unapproved" and result.calls == 6 and result.revisions == 2
    assert result.candidate == "候选色彩2" and result.issues == [ISSUE]
    assert client.requests[-1][0] == "review"


@pytest.mark.parametrize("reviews", [
    ["invalid", "invalid"], [{"decision": "pass", "issues": [ISSUE]}] * 2,
    [{"decision": "pass", "issues": []}] * 2,
    [{"decision": "pass", "issues": [], "evidence": {k: "虚构引文" for k in EDIT}}] * 2,
])
def test_malformed_review_or_missing_evidence_never_ready(reviews):
    result = loop(Script({"prompt": "生成的指令"}, *reviews))
    assert result.status == "failed" and result.calls == 3 and result.revisions == 0


def test_wire_retries_and_parse_repairs_share_budget_with_semantic_steps():
    client = Script(AiCallError("限流", retryable=True), "非法", {"prompt": "红色外壳"},
                    AiCallError("超时", retryable=True))
    result = loop(client, max_calls=4)
    assert result.status == "failed" and result.calls == len(client.requests) == 4
    assert "上限" in result.error and result.revisions == 0


def test_manual_edit_and_grounded_dialogue_patches_preserve_other_fields():
    draft = {**EDIT, "color": "红金"}
    reply = {"assistant_message": "改为红银。", "proposed_changes": {"color": "红银"},
             "evidence": {"color": "红银"}, "questions": [], "options": ["红蓝渐变"]}
    client = Script(reply)
    answer = dialogue(client, RemixConfig(), facts={}, draft=draft, history=[], message="改成红银",
                      image=b"image-not-permitted", guard=lambda: None, clean=lambda d: d)
    assert len(client.requests) == 1 and client.requests[0][2] is None and answer.observation == ""
    changed = merge_plan(draft, answer.proposed_changes)
    assert changed["keep"] == EDIT["keep"] and changed["color"] == "红银" and changed["visual"] == ""
    assert merge_plan(changed, {"color": "红色与哑光银"})["color"] == EDIT["color"]
    with pytest.raises(ValidationError):
        merge_plan(changed, {"status": "ready"})


def test_malformed_candidates_and_unsupported_patches_rejected():
    bad = {"assistant_message": "已修改", "proposed_changes": {"color": "红银"},
           "evidence": {"color": "明确同意红银"}, "questions": [], "options": []}
    with pytest.raises(AiCallError, match="依据"):
        dialogue(Script(bad, bad), RemixConfig(), facts={}, draft=EDIT, history=[], message="再聊聊",
                 clean=lambda d: d, guard=lambda: None)
    assert loop(Script({"prompt": "English only"}, {"prompt": "still English"})).status == "failed"


def test_observe_only_when_allowed_and_keep_visual_observation_separate():
    reply = {"assistant_message": "想用于哪个场景？", "proposed_changes": {}, "evidence": {},
             "questions": ["想用于哪个场景？"], "options": ["保留轮廓，换色，在家用", "借记忆创意重设形态，在展馆用"]}
    client = Script({"observation": "表面有木纹外观"}, reply)
    args = {"facts": {"confirmed_tags": {"color": {"value": "红", "source": "已确认"}}, "nas_path": "绝不发"},
            "draft": {}, "history": [], "message": "想重新设计", "guard": lambda: None, "clean": lambda d: d}
    answer = dialogue(client, RemixConfig(allow_images=True), **args, image=b"preprocessed")
    assert answer.observation == "表面有木纹外观" and not answer.proposed_changes and len(answer.options) == 2
    observed, request = client.requests
    assert observed[0] == "observe" and observed[2] == b"preprocessed"
    assert request[2] is None and request[1]["visual_observation"] == answer.observation
    assert "nas_path" not in request[1]["source_facts"]


def test_access_revoked_before_request_aborts_without_fake_failure():
    def deny(_):
        raise PermissionError("权限撤回")

    client = Script({"prompt": prompt_text(EDIT)})
    with pytest.raises(PermissionError):
        run_loop(client, RemixConfig(), plan=EDIT, facts={}, observation="", on_step=deny, clean=lambda d: d)
    assert client.requests == []


def test_hard_timeout_and_plain_transport_statistics(tmp_path, database):
    cipher = SecretCipher(tmp_path / "key")
    config = AiConfig(model_text="configured", model_vision="configured-v",
                      api_key_enc=SecretStr(cipher.encrypt("test-only")), retries=0)
    async def slow(_request):
        await asyncio.sleep(20)
        pytest.fail("超时请求应及时取消")
    with_timeout = AiClient(config, database, cipher, httpx.MockTransport(slow))
    try:
        result = loop(with_timeout, total_timeout_s=1)
        assert result.status == "failed" and result.calls == 1 and "超时" in result.error
        with database.session() as db:
            row = db.scalars(select(AiCall)).one()
            assert row.kind == "remix_generate" and row.success is False
    finally:
        with_timeout.close()


def test_real_adapter_shares_vision_validation_only_sends_small_jpeg_and_usage(tmp_path, database):
    cipher = SecretCipher(tmp_path / "key")
    config = AiConfig(model_text="configured", model_vision="configured-v",
                      api_key_enc=SecretStr(cipher.encrypt("test-only")), retries=0)
    requests = []
    def handler(req):
        payload = json.loads(req.content)
        requests.append(payload)
        reply = ({"observation": "外观呈银色"} if payload["model"] == "configured-v" else
                 {"assistant_message": "要改哪里？", "proposed_changes": {}, "evidence": {}, "questions": [], "options": []})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}],
                                         "usage": {"total_tokens": 12}})
    client = AiClient(config, database, cipher, httpx.MockTransport(handler))
    try:
        args = {"facts": {}, "draft": EDIT, "history": [], "message": "试试看",
                "guard": lambda: None, "clean": lambda d: d}
        with pytest.raises(AiCallError, match="JPEG"):
            dialogue(client, RemixConfig(allow_images=True), **args, image=b"raw")
        assert not requests
        stream = BytesIO()
        with Image.new("RGB", (24, 10)) as im:
            im.save(stream, "JPEG")
        answer = dialogue(client, RemixConfig(allow_images=True), **args, image=stream.getvalue())
        assert answer.observation == "外观呈银色"
        assert len(requests) == 2 and requests[0]["messages"][1]["content"][1]["type"] == "image_url"
        assert "image_url" not in str(requests[1])
        with database.session() as db:
            rows = list(db.scalars(select(AiCall)))
            assert [r.kind for r in rows] == ["remix_observe", "remix_dialogue"]
            assert all(r.success and r.total_tokens == 12 for r in rows)
    finally:
        client.close()


def test_unconfigured_model_does_not_claim_success(tmp_path, database):
    client = AiClient(AiConfig(), database, SecretCipher(tmp_path / "key"))
    try:
        result = loop(client)
        assert result.status == "failed" and result.calls == 0 and "模型未配置" in result.error
    finally:
        client.close()
    assert template_id().startswith("remix-")


def test_subject_of_direction_choice_forwarded_without_promoting_unselected_option():
    first, second = "保留按键，改外壳配色，在家用", "仅借记忆创意重做外形，用于展馆"
    previous = {"role": "assistant", "content": "你倾向哪个方向？",
                "options": [first, second], "questions": ["选一个还是组合？"], "internal_notes": "不外发"}
    user = "我选择第二个"
    response = {"assistant_message": "以记忆为灵感重新设计。", "proposed_changes": {"reference_mode": "inspire"},
                "evidence": {"reference_mode": "第二个"}, "options": [], "questions": []}
    client = Script(response)
    answer = dialogue(client, RemixConfig(), facts={}, draft={}, history=[previous], message=user,
                      guard=lambda: None, clean=lambda d: d)
    sent = client.requests[0][1]["previous_turns"][0]
    assert sent["options"] == [first, second] and "internal_notes" not in sent
    assert merge_plan({}, answer.proposed_changes)["keep"] == ""


def test_explicit_manual_conflict_across_fields_and_sensitive_confirmed_target():
    assert "禁止" in confirmation_problem({**EDIT, "avoid": "禁止哑光银"})
    plan = {**EDIT, "goal": "必须印内部账号"}
    result = run_loop(Script(), RemixConfig(), plan=plan, facts={}, observation="", on_step=lambda _: None,
                      clean=lambda d: {"plan": {**d["plan"], "goal": "必须印[已省略]"}})
    assert result.status == "needs_user" and result.calls == 0


def test_model_output_cannot_change_state_or_clear_an_unrelated_property_without_evidence():
    invalid = {"assistant_message": "已经确认", "proposed_changes": {"status": "ready"},
               "evidence": {"status": "确认"}, "questions": [], "options": []}
    with pytest.raises(AiCallError):
        dialogue(Script(invalid, invalid), RemixConfig(), facts={}, draft=EDIT, history=[], message="确认",
                 guard=lambda: None, clean=lambda d: d)
    invalid["proposed_changes"], invalid["evidence"] = {"keep": ""}, {}
    with pytest.raises(AiCallError):
        dialogue(Script(invalid, invalid), RemixConfig(), facts={}, draft=EDIT, history=[], message="确认",
                 guard=lambda: None, clean=lambda d: d)


def test_inspiration_explicitly_disclaims_original_outline():
    assert confirmation_problem({**INSPIRE, "goal": "不保留原磁带轮廓", "keep": "只保留记忆创意，不必保留外形",
                                 "change": "方形改成圆形"}) is None


def test_remix_omni_observation_uses_direct_text_stream_and_passes_observation_to_text_model(tmp_path, database):
    cipher = SecretCipher(tmp_path / "key")
    config = AiConfig(model_vision="qwen3.8-omni-flash", model_text="qwen4-max", retries=0,
                      api_key_enc=SecretStr(cipher.encrypt("fixture-token")))
    received = []

    def handler(request):
        payload = json.loads(request.content)
        received.append(payload["model"])
        assert request.url.path.endswith("/chat/completions")
        if payload["model"] == config.model_vision:
            assert payload["stream"] is True and payload["modalities"] == ["text"]
            assert payload["stream_options"] == {"include_usage": True}
            assert payload["reasoning_effort"] == "none" and payload["max_tokens"] == 4096
            assert payload["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
            frames = [
                {"choices": [{"delta": {"reasoning_content": "假的思考片段"}}]},
                {"choices": [{"delta": {"content": '{"observation":"红色外观"}'}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"total_tokens": 8}},
            ]
            events = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames)
            return httpx.Response(200, text=events + "data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"})
        assert payload["model"] == config.model_text and payload["enable_thinking"] is False
        assert payload["max_completion_tokens"] == 4096 and "reasoning_effort" not in payload
        assert "stream" not in payload and "max_tokens" not in payload
        data = json.loads(payload["messages"][1]["content"])
        assert data["visual_observation"] == "红色外观"
        reply = {"assistant_message": "想怎么调整配色？", "proposed_changes": {}, "evidence": {},
                 "options": [], "questions": []}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": "stop"}]})

    image = BytesIO()
    with Image.new("RGB", (20, 20), "red") as picture:
        picture.save(image, format="JPEG")
    client = AiClient(config, database, cipher, httpx.MockTransport(handler))
    try:
        reply = dialogue(client, RemixConfig(allow_images=True), facts={}, draft={}, history=[],
                         message="帮我改改颜色", image=image.getvalue(), guard=lambda: None, clean=lambda data: data)
        assert reply.observation == "红色外观" and received == [config.model_vision, config.model_text]
    finally:
        client.close()


@pytest.mark.parametrize(("invalid", "expected_hint"), [
    ({"proposed_changes": {"color": "红色"}, "evidence": {"color": "保密的伪引文"}},
     "evidence 须从 user_message 逐字复制连续原文（color）"),
    ({"proposed_changes": {"保密的未知字段": "保密内容"}, "evidence": {"保密的未知字段": "红色"}},
     "出现未允许字段"),
    ({"proposed_changes": [], "evidence": {}}, "proposed_changes 应为 JSON 对象"),
])
def test_dialogue_repair_identifies_only_safe_fields_and_error_kind(invalid, expected_hint):
    valid = {"assistant_message": "按红色改壳。", "proposed_changes": {"color": "红色"},
             "evidence": {"color": "红色"}, "options": [], "questions": []}
    seen = []

    class RepairScript(Script):
        def remix_once(self, task, instruction, data, **kwargs):
            seen.append(instruction)
            return super().remix_once(task, instruction, data, **kwargs)

    args = dict(facts={}, draft={}, history=[], message="只将外壳改成红色",
                guard=lambda: None, clean=lambda data: data)
    wrong = {**valid, **invalid}
    answer = dialogue(RepairScript(wrong, valid), RemixConfig(), **args)
    assert answer.proposed_changes == {"color": "红色"} and len(seen) == 2
    assert expected_hint in seen[-1] and "保密" not in seen[-1] and args["message"] not in seen[-1]
    with pytest.raises(AiCallError) as exc:
        dialogue(RepairScript(wrong, wrong), RemixConfig(), **args)
    assert expected_hint in exc.value.message and "保密" not in exc.value.message
