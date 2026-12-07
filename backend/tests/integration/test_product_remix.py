"""从正常发布的库内资产进入；模型替身只验证业务契约。"""
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from threading import Event
import zipfile

import pytest
from sqlalchemy import func, select

from app.db.models import Oplog, RemixAction, RemixConfirmation, RemixMessage, RemixRun, Setting
from app.services.features import KEY
from app.services.remix import ai
from test_catalog_access import published

BASE = "/api/remix/sessions"


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def enable(flow, active=True):
    with flow.client.app.state.database.session() as db:
        flags = db.scalar(select(Setting).where(Setting.key == KEY))
        value = {"revision": 1, "flags": {"catalog.remix": active}}
        if flags:
            flags.value = value
        else:
            db.add(Setting(key=KEY, value=value, encrypted=False))


@pytest.fixture
def session_flow(published):
    flow, _, root, files, products, _ = published
    file = files["05 详情页/辅图.png"]
    create = {"request_id": "first", "product_id": products["item"].id, "file_id": file.id}
    assert flow.call("one", "POST", BASE, create).status_code == 403
    enable(flow)
    room = ok(flow.call("one", "POST", BASE, create))
    assert room["file_id"] == file.id and room["observation"] == ""
    return flow, root / file.rel_path, create, room


def action(flow, sid, verb, endpoint, key, rev, **kwargs):
    return flow.call("one", verb, f"{BASE}/{sid}/{endpoint}",
                     {"request_id": key, "expected_revision": rev, **kwargs})


def confirm_plan(flow, sid, rev=1):
    updated = ok(action(flow, sid, "PATCH", "plan", "edit", rev, changes={
        "reference_mode": "edit", "goal": "磁带音箱外壳改色", "keep": "轮廓和按键布局",
        "color": "红色与哑光银", "avoid": "金色", "output": "正面效果图"}))
    rev = updated["revision"]
    ok(action(flow, sid, "POST", "confirm", "confirm", rev))
    return rev


def fake_run(on_step, prompt):
    args = dict(candidate="", issues=[], calls=1, revisions=0, error="", model="测试替身", templates="测试")
    on_step(SimpleNamespace(status="generating", **args))
    args.update(candidate=prompt, calls=2)
    on_step(SimpleNamespace(status="checking", **args))
    final = SimpleNamespace(status="ready", **args)
    on_step(final)
    return final


def test_export_is_bound_version_and_permissions(session_flow, monkeypatch):
    flow, path, create, room = session_flow
    sid = room["id"]
    call = lambda endpoint, user="one": flow.call(user, "GET", f"{BASE}/{sid}{endpoint}")
    assert ok(flow.call("one", "POST", BASE, create))["id"] == sid
    assert flow.call("one", "POST", BASE, {**create, "file_id": create["file_id"] + 1}).status_code == 409
    assert [r["id"] for r in ok(flow.call("one", "GET", BASE + f'?product_id={create["product_id"]}&file_id={create["file_id"]}'))] == [sid]
    assert path.read_bytes() == call("/original").content
    assert call("/export").status_code == call("/result").status_code == 409
    assert call("", "first").status_code == call("/original", "first").status_code == 404
    rev = confirm_plan(flow, sid)
    prompt = "以随附原图为编辑基准，保留轮廓和按键布局，只把外壳改为红色与哑光银，禁用金色，呈现正面效果图。"
    monkeypatch.setattr(ai, "run_loop", lambda *a, on_step, **kw: fake_run(on_step, prompt))
    ok(action(flow, sid, "POST", "runs", "generate", rev))
    ok(action(flow, sid, "POST", "runs", "generate", rev))
    ok(action(flow, sid, "POST", "confirm", "confirm", rev))
    assert flow.client.app.state.jobs.wait_idle(10)
    ready = ok(call(""))
    assert len(ready["runs"]) == 1 and ok(call("/result"))["prompt"] == prompt
    rid = ready["runs"][0]["id"]
    assert ok(call(f"/runs/{rid}"))["calls"] == 2
    assert call(f"/runs/{rid}", "first").status_code == 404
    bundle = call("/export")
    assert bundle.status_code == 200
    with zipfile.ZipFile(BytesIO(bundle.content)) as z:
        assert set(z.namelist()) == {"辅图.png", "生图提示词.txt"}
        assert sha256(z.read("辅图.png")).digest() == sha256(path.read_bytes()).digest()
        assert z.read("生图提示词.txt").decode() == prompt
    with flow.client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).select_from(RemixConfirmation)) == 1
        assert not any(prompt in str(row.after) for row in db.scalars(select(Oplog)))
    old = path.read_bytes()
    path.write_bytes(old[::-1])
    assert call("/export").status_code >= 400
    assert call("/original").status_code >= 400
    path.write_bytes(old)
    enable(flow, False)
    assert call("/export").status_code == 403
    assert call("").status_code == 403


def test_stale_worker_cannot_overwrite_and_new_direction_is_independent(session_flow, monkeypatch):
    flow, _, create, room = session_flow
    sid, jobs = room["id"], flow.client.app.state.jobs
    started, proceed = Event(), Event()
    def wait_then_generate(*a, on_step, **kw):
        started.set()
        assert proceed.wait(8)
        return fake_run(on_step, "过期候选")
    monkeypatch.setattr(ai, "run_loop", wait_then_generate)
    rev = confirm_plan(flow, sid)
    ok(action(flow, sid, "POST", "runs", "run", rev))
    try:
        assert started.wait(4)
        assert action(flow, sid, "POST", "runs", "other-run", rev).status_code == 409
        change = ok(action(flow, sid, "PATCH", "plan", "new-color", rev, changes={"color": "红与黑"}))
        assert change["confirmed_revision"] is None and change["plan"]["keep"] == "轮廓和按键布局"
        assert action(flow, sid, "PATCH", "plan", "tab-2", rev, changes={"color": "绿"}).status_code == 409
    finally:
        proceed.set()
    assert jobs.wait_idle(8)
    assert ok(flow.call("one", "GET", f"{BASE}/{sid}"))["runs"][0]["status"] == "stale"
    assert flow.call("one", "GET", f"{BASE}/{sid}/result").status_code == 409
    second = ok(flow.call("one", "POST", BASE, {**create, "request_id": "second"}))
    assert second["id"] != sid and second["plan"]["color"] == ""


def test_dialogue_is_incremental_replay_and_restart(session_flow, monkeypatch):
    flow, _, _, room = session_flow
    sid = room["id"]
    images = []
    def reply(*args, image, message, **kwargs):
        images.append(image)
        changes = {"color": "红银"} if message == "改成红银" else {}
        return SimpleNamespace(proposed_changes=changes, assistant_message="已记下", options=["包装方向", "配色方向"],
                               questions=[], observation="")
    monkeypatch.setattr(ai, "dialogue", reply)
    rev = confirm_plan(flow, sid)
    chat = lambda key, revision, text: action(flow, sid, "POST", "messages", key, revision, text=text)
    ok(chat("hi", rev, "谢谢"))
    assert ok(chat("hi", rev, "谢谢"))["revision"] == rev
    assert chat("hi", rev, "改成红银").status_code == 409
    changed = ok(chat("silver", rev, "改成红银"))
    assert images == [None, None] and len(changed["messages"]) == 4
    assert changed["revision"] == rev + 1 and changed["plan"]["color"] == "红银"
    assert changed["plan"]["keep"] == "轮廓和按键布局" and "包装方向" not in str(changed["plan"])
    assert changed["confirmed_revision"] is None
    assert action(flow, sid, "PATCH", "plan", "unauthorized-field", rev+1, changes={"owner_id":"2"}).status_code == 422
    state = flow.client.app.state
    with state.database.session() as db:
        last = db.scalar(select(RemixAction).where(RemixAction.request_key == "silver"))
        last.state = "pending"
    state.remix.recover()
    resumed = ok(flow.call("one", "GET", f"{BASE}/{sid}"))
    assert not resumed["pending_message"] and "中断" in resumed["message_error"]


def test_real_orchestration_after_dialogue_with_injected_transport(session_flow, monkeypatch):
    import json
    flow, path, _, room = session_flow
    state = flow.client.app.state
    sid = room["id"]
    label = "用声音保存记忆"
    msg = label + "，仅借原图创意，外形重新设计。"
    fields = {"goal": label, "reference_mode": "inspire", "change": "外形重新设计"}
    candidate = "以随附原图为创意参考，用声音保存记忆，外形重新设计。"
    phases = []

    def model(task, instruction, data, *, image, deadline, before_request):
        before_request()
        phases.append(task)
        assert image is None
        if task == "dialogue":
            assert data["user_message"] == msg
            return json.dumps({"assistant_message": "已记录新的参考方式。", "options": [], "questions": [],
                "proposed_changes": fields, "evidence": {**fields, "reference_mode": "仅借原图创意"}})
        assert "previous_turns" not in data and "user_message" not in data
        assert data["fixed_plan"]["reference_mode"] == "inspire"
        if task == "generate":
            return json.dumps({"prompt": candidate})
        assert task == "review" and data["candidate"] == candidate
        return json.dumps({"decision": "pass", "issues": [], "evidence": {**fields, "reference_mode": "原图为创意参考"}})

    monkeypatch.setattr(state.ai.client(), "remix_once", model)
    changed = ok(action(flow, sid, "POST", "messages", "message", 1, text=msg))
    assert changed["plan"]["change"] == "外形重新设计"
    rev = changed["revision"]
    ok(action(flow, sid, "POST", "confirm", "confirm", rev))
    ok(action(flow, sid, "POST", "runs", "run", rev))
    assert state.jobs.wait_idle(8)
    assert phases == ["dialogue", "generate", "review"]
    response = flow.call("one", "GET", f"{BASE}/{sid}/result")
    assert ok(response)["prompt"] == candidate and "no-store" in response.headers["cache-control"]
    with zipfile.ZipFile(BytesIO(flow.call("one", "GET", f"{BASE}/{sid}/export").content)) as z:
        assert z.read("辅图.png") == path.read_bytes() and z.read("生图提示词.txt").decode() == candidate


def test_reviewer_question_requires_a_changed_plan_before_another_run(session_flow, monkeypatch):
    flow, _, _, room = session_flow
    sid = room["id"]
    rev = confirm_plan(flow, sid)
    def ask(*args, on_step, **kwargs):
        outcome = ai.Step(status="needs_user", issues=[{"field": "keep", "problem": "轮廓要求冲突", "fix": "请选择一种轮廓"}])
        on_step(outcome)
        return outcome
    monkeypatch.setattr(ai, "run_loop", ask)
    ok(action(flow, sid, "POST", "runs", "ask", rev))
    assert flow.client.app.state.jobs.wait_idle(8)
    assert action(flow, sid, "POST", "runs", "same-plan", rev).status_code == 409
    assert len(ok(flow.call("one", "GET", f"{BASE}/{sid}"))["runs"]) == 1
    changed = ok(action(flow, sid, "PATCH", "plan", "answer", rev, changes={"keep": "使用原来的方形轮廓，保留按键"}))
    ok(action(flow, sid, "POST", "confirm", "confirm-answer", changed["revision"]))
    next_run = ok(action(flow, sid, "POST", "runs", "answered", changed["revision"]))
    assert next_run["receipt"]["revision"] == changed["revision"]
    assert len(next_run["runs"]) == 2


def test_interrupted_job_cannot_be_requeued_by_admin(session_flow):
    from app.db.models import Job
    flow, _, _, room = session_flow
    sid = room["id"]
    rev = confirm_plan(flow, sid)
    prompt = f"{BASE}/{sid}/runs"
    requested = ok(flow.call("one", "POST", prompt, {"expected_revision": rev, "request_id": "fail"}))
    rid = requested["runs"][0]["id"]
    state = flow.client.app.state
    assert state.jobs.wait_idle(8)
    run = ok(flow.call("one", "GET", f"{prompt}/{rid}"))
    assert run["status"] == "failed" and run["error"]
    with state.database.session() as db:
        job = db.scalar(select(Job).where(Job.kind == "remix_prompt"))
        assert job.status == "failed"
        jid = job.id
        job.status = "running"
        db.get(RemixRun, rid).status = "reviewing"
    state.jobs.recover()
    failed = ok(flow.call("one", "GET", f"{prompt}/{rid}"))
    assert failed["status"] == "failed" and "重启" in failed["error"]
    assert flow.call("admin", "POST", f"/api/admin/jobs/{jid}/retry").json()["code"] == "remix_retry_by_owner"
    retried = ok(flow.call("one", "POST", prompt, {"expected_revision": rev, "request_id": "retry"}))
    assert len(retried["runs"]) == 2 and retried["runs"][0]["id"] != rid


def test_request_conflict_detail_stays_out_of_general_log(session_flow):
    flow, _, _, room = session_flow
    sid = room["id"]
    marker = "仅会话中可见的澄清问题"
    changed = ok(action(flow, sid, "PATCH", "plan", "conflict", 1, changes={"questions": marker}))
    response = action(flow, sid, "POST", "confirm", "cannot-confirm", changed["revision"])
    assert response.status_code == 409 and marker in response.json()["message"]
    with flow.client.app.state.database.session() as db:
        assert not any(marker in str(row.after) for row in db.scalars(select(Oplog)))


def test_refresh_and_replay_while_dialogue_in_flight(session_flow, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    flow, _, _, room = session_flow
    started, release = Event(), Event()
    sid = room["id"]
    def reply(*args, **kwargs):
        started.set()
        assert release.wait(6)
        return SimpleNamespace(proposed_changes={"goal": "另做外壳"}, assistant_message="已更新",
                               options=[], questions=[], observation="")
    monkeypatch.setattr(ai, "dialogue", reply)
    def send(key, text):
        return action(flow, sid, "POST", "messages", key, 1, text=text)
    with ThreadPoolExecutor(max_workers=1) as executor:
        initial = executor.submit(send, "same", "另做外壳")
        try:
            assert started.wait(3)
            assert ok(flow.call("one", "GET", f"{BASE}/{sid}"))["pending_message"]
            replay = ok(send("same", "另做外壳"))
            assert replay["pending_message"] and len(replay["messages"]) == 1
            assert replay["receipt"]["state"] == "pending" and replay["receipt"]["revision"] is None
            assert send("same", "改材质").status_code == 409
            assert send("different", "改材质").status_code == 409
            assert action(flow, sid, "POST", "confirm", "early", 1).status_code == 409
        finally:
            release.set()
        final = ok(initial.result())
    assert len(final["messages"]) == 2 and final["revision"] == 2
    assert final["receipt"]["revision"] == 2 and final["receipt"]["state"] == "done"


def test_shared_file_acl_withdrawn_blocks_all_session_reads(session_flow, monkeypatch):
    from app.services.nas import NasPermissionDenied
    flow, _, create, room = session_flow
    sid = room["id"]
    rev = confirm_plan(flow, sid)
    state = flow.client.app.state
    monkeypatch.setattr(ai, "run_loop", lambda *a, on_step, **kw: fake_run(on_step, "保留按键"))
    rid = ok(action(flow, sid, "POST", "runs", "generate", rev))["runs"][0]["id"]
    assert state.jobs.wait_idle(5)
    from app.db.models import UserSession
    from app.services.auth.service import token_hash
    with state.database.session() as db:
        session_id = db.scalar(select(UserSession.id).where(UserSession.token_hash == token_hash(flow.cookies["one"])))
    fs = state.auth.pool.get(session_id)
    def denied(*args):
        raise NasPermissionDenied("测试中模拟收回所选文件的读取权限")
    monkeypatch.setattr(fs, "open_read", denied)
    for endpoint in ("", "/preview", "/original", "/export", "/result", f"/runs/{rid}"):
        assert flow.call("one", "GET", f"{BASE}/{sid}{endpoint}").status_code == 403
    assert flow.call("one", "GET", BASE + f'?product_id={create["product_id"]}&file_id={create["file_id"]}').status_code == 403


def test_replay_returns_original_receipt_after_newer_revision_and_run(session_flow, monkeypatch):
    flow, _, create, room = session_flow
    sid = room["id"]
    monkeypatch.setattr(ai, "run_loop", lambda *args, on_step, **kw: fake_run(on_step, "测试提示词"))
    rev = confirm_plan(flow, sid)
    first = ok(action(flow, sid, "POST", "runs", "first-run", rev))["receipt"]
    assert flow.client.app.state.jobs.wait_idle(5)
    assert first == {"request_id": "first-run", "operation": "runs", "state": "done",
                     "revision": rev, "run_id": first["run_id"]}
    changed = ok(action(flow, sid, "PATCH", "plan", "change", rev, changes={"color": "深红色"}))
    new_rev = changed["revision"]
    ok(action(flow, sid, "POST", "confirm", "confirm-next", new_rev))
    second = ok(action(flow, sid, "POST", "runs", "second-run", new_rev))["receipt"]
    replay = ok(action(flow, sid, "POST", "runs", "first-run", rev))
    assert replay["receipt"] == first and replay["revision"] == new_rev
    assert len(replay["runs"]) == 2 and replay["runs"][0]["id"] == second["run_id"] != first["run_id"]
    assert ok(flow.call("one", "POST", BASE, create))["receipt"] == room["receipt"]


def test_room_reports_live_model_with_simulated_storage(session_flow):
    flow, _, _, room = session_flow
    assert room["model_mode"] == "dev"
    app_config = flow.client.app.state.remix.auth.config
    app_config.ai.provider = "bailian"
    assert app_config.mode == "dev"
    detail = ok(flow.call("one", "GET", f"{BASE}/{room['id']}"))
    assert detail["model_mode"] == "prod"
