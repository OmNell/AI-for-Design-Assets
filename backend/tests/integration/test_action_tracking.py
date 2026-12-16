"""每个写入口都应选择业务回执、通用请求记录或明确的专用机制。"""
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pkgutil import iter_modules
from threading import Event

from fastapi.routing import APIRoute
from sqlalchemy import select

from app import api
from app.api.action_tracking import ActionRoute, TrackedAction
from app.api.submissions import SubmissionRoute
from app.db.models import ActiveAction, Oplog
from test_auth_roles import client, login


def test_mutation_routes_have_an_explicit_policy():
    # 分片和自然过期后的上传沿用设备凭据；预检、诊断和检索沿用各自的记录。
    specialised = {
        "auth": {"login", "logout"}, "features": {"preview"},
        "catalog": {"many", "create_bundle"},  # 下载请求仅预检或创建短时清单，实际读文件按访问日志逐件审计。
        "ai_runtime": {"test_connection"}, "nas_settings": {"browse", "connect", "validate"},
        "postops": {"precheck"},
        "search": {"search", "click", "page", "suggestions"},
        "usage": {"activity", "members", "uploads", "sensitive", "search_statistics"},  # 活跃记录按账号和日期去重，明细和检索统计接口仅查询。
        "upload": {"precheck", "pause", "chunk", "complete"},
    }
    exempt = {(module, name) for module, names in specialised.items() for name in names}
    observed = set()
    for module in iter_modules(api.__path__):
        router = getattr(import_module(f"app.api.{module.name}"), "router", None)
        for route in getattr(router, "routes", ()):
            if not isinstance(route, APIRoute) or not route.methods.intersection({"POST", "PUT", "PATCH", "DELETE"}):
                continue
            if isinstance(route, SubmissionRoute):
                continue
            if isinstance(route, ActionRoute) and any(isinstance(dep.dependency, TrackedAction) for dep in route.dependencies):
                continue
            observed.add((module.name, route.name))
    assert observed == exempt


def test_duplicate_requests_link_to_durable_receipt_and_do_not_repeat_action(client, monkeypatch):
    user_id = login(client, "admin-demo")["id"]
    entered, release = Event(), Event()
    actual = client.app.state.jobs.retry
    calls = []

    def blocked(*args, **kwargs):
        calls.append(1)
        entered.set()
        assert release.wait(8)
        return actual(*args, **kwargs)

    monkeypatch.setattr(client.app.state.jobs, "retry", blocked)
    path = "/api/admin/jobs/99/retry"
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(client.post, path)
        try:
            assert entered.wait(4)
            second = client.post(path)
            assert (second.status_code, second.json()["code"]) == (409, "action_in_progress")
            receipt = second.json()["detail"]["receipt_id"]
            with client.app.state.database.session() as session:
                assert session.get(ActiveAction, receipt) is not None
        finally:
            release.set()
        assert first.result().status_code == 404
    assert calls == [1]
    with client.app.state.database.session() as session:
        events = list(session.scalars(select(Oplog).where(Oplog.action == "重试后台任务请求").order_by(Oplog.id)))
        assert [event.result for event in events] == ["已受理", "重复请求", "失败"]
        assert {event.user_id for event in events} == {user_id}
        assert events[0].id == events[1].after["receipt_id"] == events[2].after["receipt_id"]
        assert events[2].after["code"] and session.get(ActiveAction, receipt) is None


def test_rejected_and_unfinished_requests_remain_visible(client):
    path = "/api/admin/roles"
    assert client.put(path, json={}).status_code == 401
    login(client)
    assert client.put(path, json={}).status_code == 403
    assert client.put(path, content="{", headers={"content-type": "application/json"}).status_code == 422
    with client.app.state.database.session() as session:
        events = list(session.scalars(select(Oplog).where(Oplog.action == "修改账号角色请求").order_by(Oplog.id)))
        assert [row.result for row in events] == ["未受理", "已受理", "失败", "未受理"]
        assert events[0].user_id is None and events[2].user_id is not None
        assert events[2].after["code"] == "forbidden" and events[3].after["code"] == "validation_error"
    identifier = client.app.state.action_receipts.start(client.app.state.auth.current(
        client.cookies["nas_workbench_session"], "本机"), "本机", "测试未完成请求", "batch", "9", None)
    client.app.state.action_receipts.recover()
    with client.app.state.database.session() as session:
        interrupted = session.scalar(select(Oplog).where(Oplog.result == "待核实"))
        assert interrupted.after["receipt_id"] == identifier
        assert session.get(ActiveAction, identifier) is None
