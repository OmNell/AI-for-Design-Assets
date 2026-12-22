"""运营简报全链路。始终使用临时数据库、模拟模型和替代的钉钉客户端。"""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db.models import (AccessLog, AiCall, BriefingDelivery, Job, Oplog, Setting, UsageCoverage, UserSession, utcnow)
from app.services.briefings import ai, dingtalk
from app.services.briefings.presentation import due, period
from app.services.briefings.settings import Configuration
from app.services.oplog import OplogService
from app.services.usage import CST
from test_auth_roles import client, login

BASE = "/api/admin/briefings"
SETTINGS, REPORTS = BASE + "/settings", BASE + "/reports"
SECRET = "fake-secret-only-for-tests"
SEND = dict(revision=1, target_index=0, confirm=True)
TARGET = dict(label="测试群", type="group", id="cidExample==", reports=True, alerts=False)
DING = dict(client_id="test-client", client_secret=SECRET, robot_code="robot", targets=[TARGET])


def current(client):
    result = client.get(SETTINGS).json()
    return {k: v for k, v in result.items() if k not in ("ai_ready", "ai_model", "has_secret", "allow_external")}


def save(client, **kwargs):
    result = client.put(SETTINGS, json={**current(client), **kwargs})
    assert result.status_code == 200, result.text
    return result.json()


def idle(client):
    assert client.app.state.jobs.wait_idle(8)


def generate(client, kind="daily", day=None):
    day = day or utcnow().astimezone(CST).date()
    queued = client.post(REPORTS, json={"kind": kind, "date": str(day)})
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "queued"
    idle(client)
    item = client.get(f"{REPORTS}/{queued.json()['id']}").json()
    assert item["status"] == "ready", item
    return item


@pytest.fixture
def robot(client, monkeypatch):
    messages = []
    monkeypatch.setattr(dingtalk, "send", lambda **kwargs: messages.append(kwargs))
    monkeypatch.setattr(dingtalk, "check", lambda **kwargs: messages.append(kwargs))
    monkeypatch.setattr(Configuration, "allow_external", property(lambda self: True))
    login(client, "admin-demo")
    return messages


def test_admin_only_and_disabled_dashboard(client):
    assert client.get(SETTINGS).status_code == 401
    login(client)
    assert client.get(REPORTS).status_code == 403
    assert client.get(REPORTS + "/1").status_code == 403
    assert client.put(SETTINGS, json={"revision": 0}).status_code == 403
    assert client.post(REPORTS + "/1/send", json=SEND).status_code == 403
    login(client, "admin-demo")
    response = client.get(SETTINGS)
    assert "no-store" in response.headers["Cache-Control"]
    assert not any(response.json()[key] for key in ("ai_enabled", "ding_enabled", "auto_send", "alerts_enabled"))
    assert client.post(BASE + "/check", json={"revision": 0}).status_code == 403
    assert client.post(REPORTS, json={"kind": "weekly", "date": "2100-01-01"}).status_code == 422
    with client.app.state.database.session() as session:
        session.add(Setting(key="feature_flags", value={"revision": 1, "flags": {"ops.usage_dashboard": False}}))
    assert client.get(SETTINGS).json()["code"] == "feature_disabled"
    assert client.get(REPORTS).status_code == 403


def test_secret_rotation_validation_and_no_echo(client):
    login(client, "admin-demo")
    result = save(client, **DING)
    assert result["has_secret"] and SECRET not in str(result)
    assert client.put(SETTINGS, json={"revision": 0}).status_code == 409
    for patch in ({"client_id": "new"}, {"targets": [TARGET, TARGET]}, {"targets": [{**TARGET, "id": "https://evil"}]},
                  {"client_secret": SECRET, "clear_secret": True}, {"sections": []}, {"depth": "unsafe"},
                  {"daily": {"enabled": True, "time": "24:00"}}, {"ding_enabled": True}, {"auto_send": True}):
        response = client.put(SETTINGS, json={**current(client), **patch})
        assert response.status_code == 422 and SECRET not in response.text
    assert save(client, client_secret="")["has_secret"]
    with client.app.state.database.session() as session:
        row = session.scalar(select(Setting).filter_by(key="briefings"))
        assert row.encrypted and SECRET not in str(row.value)
        assert client.app.state.cipher.decrypt(row.value["secret_enc"]) == SECRET
        audit = str(session.execute(select(Oplog.before, Oplog.after)).all())
        assert SECRET not in audit and TARGET["id"] not in audit and "secret_enc" not in audit
    assert not save(client, clear_secret=True)["has_secret"]


def test_preview_real_queue_private_details_model_fallback_and_history(client, monkeypatch):
    login(client, "admin-demo")
    missing = generate(client, day=date(2000, 2, 29))
    assert missing["data"]["coverage"] == "unavailable"
    assert all(m["value"] is None for m in missing["data"]["metrics"])
    local = generate(client)
    assert local["mode"] == "local" and local["data"]["coverage"] == "partial"
    assert "admin-demo" in str(local["data"]["sections"]) and "admin-demo" not in local["data"]["preview"]
    save(client, sections=["activity", "review"], ai_enabled=True, depth="short")
    report = generate(client, "weekly")
    assert report["mode"] == "ai"
    assert {s["key"] for s in report["data"]["sections"]} == {"activity", "review"}
    assert "上传文件" not in report["data"]["preview"]
    assert "admin-demo" not in report["data"]["preview"]
    assert len(report["data"]["preview"].encode()) < 3500

    def unavailable(client, data, depth):
        assert list(data) == ["metrics"] and "admin-demo" not in str(data)
        assert {m["section"] for m in data["metrics"]} == {"activity", "review"}
        raise RuntimeError(SECRET)

    monkeypatch.setattr(ai, "summarize", unavailable)
    failed = generate(client, "monthly")
    assert failed["mode"] == "fallback" and SECRET not in str(failed)
    history = client.get(REPORTS, params={"page_size": 1}).json()
    assert history["total"] == 4 and len(history["items"]) == 1 and "data" not in history["items"][0]
    assert client.get(REPORTS + "?kind=weekly").json()["total"] == 1
    assert client.get(REPORTS + "/200").status_code == 404


def test_check_test_and_manual_delivery_dedup(client, robot):
    save(client, **DING)
    assert client.post(BASE + "/check", json={"revision": 1}).status_code == 200
    assert robot == [{"client_id": "test-client", "client_secret": SECRET}]
    assert client.post(BASE + "/test", json={**SEND, "confirm": False}).status_code == 422
    assert client.post(BASE + "/test", json=SEND).status_code == 200
    assert "测试" in robot[-1]["text"]
    item = generate(client)
    path = f"{REPORTS}/{item['id']}"
    assert client.post(path + "/send", json=SEND).status_code == 403
    save(client, ding_enabled=True, auto_send=True)
    assert client.post(path + "/send", json=SEND).status_code == 409
    body = {**SEND, "revision": 2}
    assert client.post(path + "/send", json=body).status_code == 200
    assert client.post(path + "/send", json=body).status_code == 409
    idle(client)
    assert len(robot) == 3 and robot[-1]["text"] == item["data"]["preview"]
    assert robot[-1]["target_id"] == TARGET["id"]
    assert client.get(path).json()["deliveries"][0]["status"] == "sent"
    save(client, targets=[{**TARGET, "label": "新名称"}])
    assert client.get(path).json()["deliveries"][0]["target_index"] == 0
    assert client.post(path + "/send", json={**SEND, "revision": 3, "retry": True}).status_code == 409
    assert not generate(client)["deliveries"]


@pytest.mark.parametrize("unknown", [False, True])
def test_delivery_explicit_retry_only(client, robot, monkeypatch, unknown):
    save(client, **DING, ding_enabled=True)
    item = generate(client)
    path = f"{REPORTS}/{item['id']}"

    def rejected(**kwargs):
        raise dingtalk.DingTalkError("测试失败", unknown=unknown)

    monkeypatch.setattr(dingtalk, "send", rejected)
    assert client.post(path + "/send", json=SEND).status_code == 200
    idle(client)
    first = client.get(path).json()["deliveries"][0]
    assert first["attempts"] == 1 and first["status"] == ("unknown" if unknown else "failed")
    monkeypatch.setattr(dingtalk, "send", lambda **kwargs: robot.append(kwargs))
    assert client.post(path + "/send", json=SEND).status_code == 409
    assert client.post(path + "/send", json={**SEND, "retry": True}).status_code == (409 if unknown else 200)
    idle(client)
    assert len(robot) == (0 if unknown else 1)
    if not unknown:
        second = client.get(path).json()["deliveries"][0]
        assert second["status"] == "sent" and second["attempts"] == 2


def test_scheduling_and_alerts_do_not_replay(client, robot):
    target = dict(label="值班", type="user", id="user-example", reports=False, alerts=True)
    now = utcnow()
    when = now.astimezone(CST).replace(hour=9, minute=0, second=0, microsecond=0)
    with client.app.state.database.session() as session:
        session.get(UsageCoverage, 1).started_at = now - timedelta(days=5)
        OplogService(session).write(None, "system", "修改角色", "user", None, None, None, "成功", "本地")
    save(client, **{**DING, "targets": [TARGET, target]}, ding_enabled=True, auto_send=True,
         alerts_enabled=True, daily=dict(enabled=True, time="09:00"))
    service = client.app.state.briefings
    service.tick(now)
    assert client.get(REPORTS).json()["total"] == 0
    with client.app.state.database.session() as session:
        OplogService(session).write(None, "system", "修改角色", "user", None, None, {"name": SECRET}, "成功", "本地")
        token = session.scalar(select(UserSession))
        for i, kind in enumerate(("nas_download", "download")):
            session.add(AccessLog(user_id=token.user_id, session_id=token.id, target_id=i,
                logical_id=str(i), kind=kind, outcome="allowed" if i else "warning", client_host="本地"))
        for i in range(4):
            session.add(AiCall(model="mock", kind="briefing", duration_ms=1, success=False))
    save(client, download_limit=2)
    service.tick(utcnow())
    service.tick(utcnow())
    idle(client)
    assert len(robot) == 1 and robot[0]["target_type"] == "user"
    assert "修改角色 1项" in robot[0]["text"] and "连续三次" in robot[0]["text"]
    assert "下载放行" in robot[0]["text"] and SECRET not in str(robot[0]["text"])
    service.tick(when + timedelta(days=1))
    service.tick(when + timedelta(days=1, minutes=1))
    idle(client)
    assert len(robot) == 2 and robot[1]["target_type"] == "group"
    assert client.get(REPORTS).json()["total"] == 2
    assert client.get(REPORTS + "?kind=daily").json()["items"][0]["source"] == "scheduled"


def test_calendar_boundaries():
    instant = datetime(2024, 4, 1, 9, 45, tzinfo=CST)
    assert due("weekly", "09:30", instant).date() == date(2024, 4, 1)
    assert due("monthly", "10:00", instant).date() == date(2024, 3, 1)
    assert period("monthly", date(2024, 2, 14), instant.date()) == (date(2024, 2, 1), date(2024, 2, 29))
    assert period("weekly", date(2024, 3, 31), instant.date()) == (date(2024, 3, 25), date(2024, 3, 31))


def test_queued_delivery_rechecks_revision_and_interrupted_never_replays(client, robot, monkeypatch):
    save(client, **DING, ding_enabled=True)
    item = generate(client)
    path = f"{REPORTS}/{item['id']}"
    service = client.app.state.briefings
    jobs = service.jobs
    real_enqueue = jobs.enqueue
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "enqueue", lambda *args, **kwargs: None)
        first = client.post(path + "/send", json=SEND).json()["deliveries"][0]
    save(client, targets=[{**TARGET, "id": "another-target"}])
    real_enqueue("briefing_send", {"delivery_id": first["id"]})
    idle(client)
    assert not robot
    old = client.get(path).json()["deliveries"][0]
    assert old["status"] == "failed" and old["target_index"] is None

    with service.write() as session:
        row = session.get(BriefingDelivery, old["id"])
        row.status = "sending"
        # 发送后、写回结果前异常退出，启动恢复会重新排队任务。
        job = Job(status="queued", kind="briefing_send", payload={"delivery_id": row.id})
        service.outbox.changed(session, job)
    real_enqueue("briefing_send", {"delivery_id": first["id"]})
    idle(client)
    assert not robot
    assert client.get(path).json()["deliveries"][0]["status"] == "unknown"


def test_revoked_owner_and_recovery_mode_stop_background_tasks(client, robot):
    from app.db.models import User
    from app.errors import AppError
    save(client, **DING, ding_enabled=True, alerts_enabled=True)
    service = client.app.state.briefings
    with service.write() as session:
        OplogService(session).write(None, "system", "完成预期文件删除", "file", None, None, None, "成功", "本地")
        owner = session.scalar(select(User).where(User.username == "admin-demo"))
        owner.roles = ["uploader"]
    with pytest.raises(AppError, match="仅管理员"):
        service.tick()
    assert client.get(REPORTS).status_code == 403
    with service.write() as session:
        session.get(User, owner.id).roles = ["admin"]
    service.auth.config.recovery.read_only = True
    with pytest.raises(AppError, match="只读"):
        service.tick()
    assert client.put(SETTINGS, json={"revision": 1}).status_code == 403
    assert not robot


def test_overdue_once_per_stage_without_raw_batch_in_preview(client):
    from app.db.models import Batch
    owner = login(client, "admin-demo")["id"]
    save(client, alerts_enabled=True)
    service = client.app.state.briefings
    with service.write() as session:
        batch = Batch(batch_no="B-ONLY-INTERNAL", project_code="P1", kind="ingest", status="待初审",
                      temp_path="内部", owner_id=owner, uploader_id=owner, won=True,
                      payload={"stage_since": (utcnow() - timedelta(days=14)).isoformat()})
        session.add(batch)
    service.tick()
    service.tick()
    history = client.get(REPORTS + "?kind=alert").json()
    assert history["total"] == 1
    data = client.get(f"{REPORTS}/{history['items'][0]['id']}").json()["data"]
    assert "审核逾期" in data["preview"] and batch.batch_no not in data["preview"]
    assert batch.batch_no in str(data["sections"])
    with service.write() as session:
        session.get(Batch, batch.id).status = "待终审"
    service.tick()
    assert client.get(REPORTS + "?kind=alert").json()["total"] == 2


def test_generic_retry_cannot_replay_report_or_delivery(client):
    login(client, "admin-demo")
    with client.app.state.database.session() as session:
        jobs = [Job(kind=kind, status="failed", payload={}) for kind in
                ("briefing_collect", "briefing_analyze", "briefing_send")]
        session.add_all(jobs)
    for job in jobs:
        result = client.post(f"/api/admin/jobs/{job.id}/retry")
        assert result.status_code == 409 and result.json()["code"] == "briefing_retry"


def test_personal_digest_uses_local_facts_for_preview_and_delivery(client, robot, monkeypatch):
    from app.services.usage import record_upload

    assert not current(client)["ding_people"]
    member = login(client)["id"]
    query = {"mode": "quick", "query": "蓝色水杯", "intent_id": "a" * 32}
    for _ in range(2):
        assert client.post("/api/search", json=query).status_code == 200
    with client.app.state.database.session() as session:
        record_upload(session, member, "B001", "私密目录/杯身设计.pdf", "a", 123, "new",
                      folder_name="P2026-0001-企业全称-春日礼盒")
    login(client, "admin-demo")
    original = generate(client)["data"]
    assert "杯身设计.pdf" in str(original["people"])
    assert not original["ding_people"] and "member-demo" not in original["preview"]

    save(client, **DING, ding_enabled=True, ding_people=True, ai_enabled=True)
    called = []

    def summarize(_client, data, depth):
        called.append(data)
        assert list(data) == ["metrics"]
        return "本期已汇总。"

    monkeypatch.setattr(ai, "summarize", summarize)
    report = generate(client)
    assert report["mode"] == "ai" and called
    data = report["data"]
    text = data["preview"]
    assert data["ding_people"] and "成员操作" in text
    for term in ("member-demo", "admin-demo", "登录1次", "检索1次", "快捷「蓝色水杯」", "零结果",
                 "上传1个文件", "春日礼盒", "杯身设计.pdf"):
        assert term in text
    assert not any(term in str(called) for term in ("member-demo", "admin-demo", "蓝色水杯", "春日礼盒", "杯身设计.pdf"))
    assert not any(term in text for term in ("企业全称", "私密目录", "P2026-0001", SECRET, "B001"))
    path = f"{REPORTS}/{report['id']}/send"
    assert client.post(path, json=SEND).status_code == 200
    idle(client)
    assert len(robot) == 1 and robot[0]["text"] == text

    historical = generate(client)
    save(client, ding_people=False)
    blocked = client.post(f"{REPORTS}/{historical['id']}/send", json={**SEND, "revision": 2})
    assert blocked.status_code == 409 and blocked.json()["code"] == "briefing_changed"
    assert len(robot) == 1


def test_auto_send_member_actions_only_for_selected_sections(client, robot):
    from app.services.usage import record_search, record_upload

    uid = login(client)["id"]
    now = utcnow()
    with client.app.state.database.session() as session:
        session.get(UsageCoverage, 1).started_at = now - timedelta(days=3)
        record_upload(session, uid, "B", "不应发出.png", "a", 21, "main", now=now)
        record_search(session, uid, "no-term", "quick", "failed", now=now)
    login(client, "admin-demo")
    save(client, **DING, ding_enabled=True, ding_people=True, auto_send=True, sections=["search"],
         daily=dict(enabled=True, time="09:00"))
    service = client.app.state.briefings
    due_at = now.astimezone(CST).replace(hour=9, minute=30) + timedelta(days=1)
    service.tick(due_at)
    idle(client)
    assert len(robot) == 1
    text = robot[0]["text"]
    assert "member-demo" in text and "失败" in text and "检索1次" in text
    assert not any(value in text for value in ("admin-demo", "上传", "登录", "不应发出"))
