"""使用看板的人员、上传和敏感操作明细在真实登录会话下的访问边界。"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import Batch, Oplog, Setting, UsageCoverage, User, UserSession, utcnow
from app.services.usage import CST, record_project, record_search, record_upload
from test_auth_roles import client, login

BOARD = "/api/usage/dashboard"
MEMBERS, UPLOADS, SENSITIVE = (BOARD + "/" + name for name in ("members", "uploads", "sensitive"))
PERIOD = {"start": "2025-03-17", "end": "2025-03-18"}
MIDNIGHT = datetime(2025, 3, 17, 16, tzinfo=timezone.utc)  # 上海 18 日零点


def records(client, url, **filters):
    result = client.post(url, json={**PERIOD, **filters})
    assert result.status_code == 200, result.text
    assert "no-store" in result.headers["cache-control"]
    return result.json()


@pytest.fixture
def team(client):
    member = login(client)["id"]
    admin = login(client, "admin-demo")["id"]
    config = client.app.state.auth.config
    config.usage.excluded_usernames = ["验收账号"]
    with client.app.state.database.session() as session:
        session.get(UsageCoverage, 1).started_at = MIDNIGHT - timedelta(days=2)
        session.get(User, member).display_name = "张晓明"
        # 责任人不同于上传人，归属以当时的上传事实为准。
        session.add(Batch(batch_no="B1", project_code="P2025-0031", kind="ingest", status="待核对",
                          owner_id=admin, uploader_id=member, temp_path="内部路径", won=True))
        folder = "P2025-0031-青禾食品-春季礼盒"
        before = MIDNIGHT - timedelta(seconds=1)
        record_upload(session, member, "B1", "单品/封面.jpg", "内部指纹", 100, "new", folder_name=folder, now=before)
        record_upload(session, member, "B1", "单品/封面.jpg", "内部指纹", 100, "new", folder_name=folder, now=MIDNIGHT)
        record_upload(session, member, "B1", "单品/侧面.jpg", "b", 200, "main", folder_name=folder, now=MIDNIGHT)
        record_upload(session, member, "B2", "定稿/礼盒.ai", "c", 300, "extra", folder_name=folder,
                      now=MIDNIGHT + timedelta(minutes=1))
        record_upload(session, admin, "B3", "预算/内部资料.pdf", "d", 900, "new",
                      folder_name="P2025-0032_星海_专属项目", now=MIDNIGHT)
        record_search(session, member, "A", "semantic", "zero", now=before)
        record_search(session, member, "B", "quick", "failed", now=MIDNIGHT)
        record_search(session, member, "C", "semantic", "pending", now=MIDNIGHT)
        record_project(session, member, 101, now=MIDNIGHT)
        record_project(session, member, 102, now=MIDNIGHT)
        # 后台首次入库时原上传人可能没有登录。
        absent = User(username="未访问")
        session.add(absent)
        session.flush()
        record_project(session, absent.id, 103, now=MIDNIGHT)
        for name in (config.nas.system_user, "验收账号"):
            excluded = User(username=name)
            session.add(excluded)
            session.flush()
            record_upload(session, excluded.id, name, "忽略.txt", "s", 9999, "new", now=MIDNIGHT)
    return member, admin


def test_personal_records_never_reveal_other_members(client, team):
    member, admin = team
    login(client)
    summary = client.get(BOARD, params={"date": PERIOD["end"]})
    assert summary.json()["can_view_team"] is False and "username" not in summary.text
    own = records(client, UPLOADS)
    assert own == records(client, UPLOADS, scope="self", user_id=member)
    assert (own["total"], own["bytes"], own["users"], own["batches"]) == (3, 600, 1, 2)
    assert {row["user_id"] for row in own["people"] + own["items"]} == {member}
    assert not any(value in str(own) for value in ("admin-demo", "专属项目", "内部资料", "内部指纹", "内部路径"))
    assert records(client, UPLOADS, q="内部资料")["total"] == 0
    for url, filters in ((MEMBERS, {}), (SENSITIVE, {"user_id": member}), (UPLOADS, {"scope": "team"}),
                         (UPLOADS, {"user_id": admin}), (UPLOADS, {"scope": "team", "user_id": member})):
        denied = client.post(url, json={**PERIOD, **filters})
        assert denied.status_code == 403 and "admin-demo" not in denied.text
    assert client.post("/api/auth/logout").status_code == 200
    for url in (MEMBERS, UPLOADS, SENSITIVE):
        assert client.post(url, json=PERIOD).status_code == 401


def test_members_are_aggregated_once_and_match_uploads_and_daily_report(client, team):
    member, admin = team
    report = client.get(BOARD, params={"date": PERIOD["end"]}).json()
    assert report["can_view_team"] is True
    first = records(client, MEMBERS, page_size=1)
    assert (first["total"], first["active"], first["uploaders"], first["max_files"]) == (3, 2, 2, 3)
    assert (first["files"], first["bytes"], first["projects"], first["searches"]) == (4, 1500, 3, 3)
    for key in ("files", "bytes", "projects", "searches"):
        assert first[key] == sum(day[key] for day in report["days"][-2:])
    assert first["items"] == [{
        "user_id": member, "username": "member-demo", "display_name": "张晓明", "active_days": 2,
        "last_active": "2025-03-18", "files": 3, "bytes": 600, "new_files": 1, "extra_files": 1, "main_files": 1,
        "projects": 2, "searches": 3, "quick": 1, "semantic": 2, "zero": 1, "failed": 1, "pending": 1,
    }]
    assert records(client, MEMBERS, q=" 晓明 ")["items"] == first["items"]
    assert records(client, MEMBERS, q="%")["total"] == 0
    assert records(client, MEMBERS, order="bytes")["items"][0]["user_id"] == admin
    assert records(client, MEMBERS, page=2, page_size=1)["items"][0]["user_id"] == admin
    inactive = records(client, MEMBERS, page=3, page_size=1)["items"][0]
    assert inactive["active_days"] == 0 and inactive["last_active"] is None and inactive["projects"] == 1
    assert records(client, UPLOADS)["total"] == 1  # 管理员默认仍是本人
    uploads = records(client, UPLOADS, scope="team", page_size=1)
    assert (uploads["total"], uploads["bytes"], uploads["users"], uploads["batches"]) == (4, 1500, 2, 3)
    assert (uploads["new_files"], uploads["main_files"], uploads["extra_files"]) == (2, 1, 1)
    assert uploads["people"][0]["user_id"] == member and uploads["people"][0]["files"] == 3
    assert len(uploads["items"]) == 1 and uploads["items"][0]["file_name"] == "礼盒.ai"
    by_member = records(client, UPLOADS, scope="team", user_id=member, q="青禾", page=2, page_size=2)
    assert by_member["total"] == 3 and by_member["bytes"] == first["items"][0]["bytes"]
    file, = by_member["items"]
    assert file["batch_status"] == "待核对" and file["batch_no"] == "B1" and file["batch_id"] is not None
    assert (file["project_code"], file["company_name"], file["project_name"]) == ("P2025-0031", "青禾食品", "春季礼盒")
    assert file["rel_path"] == "单品/封面.jpg" and file["uploaded_at"] == "2025-03-17T23:59:59+08:00"
    midnight = records(client, UPLOADS, scope="team", start=PERIOD["end"], category="main")
    assert midnight["total"] == 1 and midnight["items"][0]["uploaded_at"] == "2025-03-18T00:00:00+08:00"
    assert records(client, UPLOADS, scope="team", end=PERIOD["start"])["total"] == 1


def test_sensitive_records_trace_real_exports_without_raw_data(client):
    login(client)
    assert client.get(BOARD + "/export").status_code == 403
    admin = login(client, "admin-demo")["id"]
    assert client.get(BOARD + "/export", params={"days": 15}).status_code == 422
    export = client.get(BOARD + "/export", params={"date": PERIOD["end"], "days": 7})
    assert export.status_code == 200 and export.content.startswith(b"\xef\xbb\xbf")
    with client.app.state.database.session() as session:
        entry = session.scalars(select(Oplog).where(Oplog.action == "导出使用日报")).one()
        assert entry.user_id == admin and entry.object_type == "usage" and entry.result == "成功"
        assert entry.after == {"end": PERIOD["end"], "days": 7}
        day = entry.ts.replace(tzinfo=timezone.utc).astimezone(CST).date().isoformat()
    log = records(client, SENSITIVE, start=day, end=day, user_id=admin, category="transfer", result="success")
    event, = log["items"]
    assert event["id"] == entry.id and event["action"] == entry.action and event["username"] == "admin-demo"
    assert not {"before", "after", "client_host", "role"}.intersection(event)
    assert records(client, SENSITIVE, start=day, end=day, category="transfer", result="failed")["total"] == 0


def test_sensitive_role_change_and_denied_attempt_each_count_once(client):
    member = login(client)["id"]
    change = {"user_id": member, "roles": ["uploader", "first_reviewer"], "enabled": True}
    assert client.put("/api/admin/roles", json=change).status_code == 403
    admin = login(client, "admin-demo")["id"]
    assert client.put("/api/admin/roles", json=change).status_code == 200
    today = utcnow().astimezone(CST).date()
    filters = {"start": str(today - timedelta(days=1)), "end": str(today), "category": "access", "level": "high"}
    first = records(client, SENSITIVE, **filters, page_size=1)
    assert (first["total"], first["high"], first["failed"]) == (2, 2, 1)
    success, = first["items"]
    assert success["result"] == "success" and success["user_id"] == admin
    second = records(client, SENSITIVE, **filters, page_size=1, page=2)
    denied, = second["items"]
    assert denied["result"] == "failed" and denied["user_id"] == member
    assert records(client, SENSITIVE, **filters, q="member-demo", result="failed")["items"] == [denied]
    assert records(client, SENSITIVE, **filters, q="%")["total"] == 0


@pytest.mark.parametrize("key", ["ops.usage_dashboard", "workbench.business_access"])
def test_dashboard_and_business_flags_protect_every_detail(client, key):
    login(client, "admin-demo")
    with client.app.state.database.session() as session:
        session.add(Setting(key="feature_flags", value={"revision": 1, "flags": {key: False}}))
    for url in (MEMBERS, UPLOADS, SENSITIVE):
        response = client.post(url, json=PERIOD)
        assert response.status_code == 403 and response.json()["code"] == "feature_disabled"
    assert client.get(BOARD + "/export").status_code == 403
    with client.app.state.database.session() as session:
        assert session.scalar(select(Oplog).where(Oplog.action == "导出使用日报")) is None


def test_dates_page_limits_and_unknown_filters(client):
    login(client, "admin-demo")
    today = utcnow().astimezone(CST).date()
    assert records(client, MEMBERS, start=str(today - timedelta(days=89)), end=str(today))["total"] == 0
    for start, end in ((today - timedelta(days=90), today), (today, today + timedelta(days=1)),
                       (today, today - timedelta(days=1)), ("0001-01-01", "0001-01-01")):
        result = client.post(MEMBERS, json={"start": str(start), "end": str(end)})
        assert result.status_code == 422 and result.json()["code"] == "invalid_usage_range"
    for url, bad in ((MEMBERS, {"order": "name"}), (UPLOADS, {"scope": "all"}), (UPLOADS, {"user_id": 0}),
                     (SENSITIVE, {"result": "unrecognised"}), (SENSITIVE, {"page_size": 101}),
                     (MEMBERS, {"page": 0}), (UPLOADS, {"q": "词" * 161}), (SENSITIVE, {"debug": True})):
        response = client.post(url, json={**PERIOD, **bad})
        assert response.status_code == 422 and response.json()["code"] == "validation_error"


def test_access_rechecks_current_role_and_session_before_loading_records(client, monkeypatch):
    from app.api import usage

    login(client, "admin-demo")
    auth = client.app.state.auth
    current = auth.context

    def revoke_before_query(*args, **kwargs):
        identity = current(*args, **kwargs)
        with auth.database.session() as session:
            if "admin" in identity.user.roles:
                session.get(User, identity.user.id).roles = []
            else:
                session.get(UserSession, identity.session_id).revoked_at = utcnow()
        return identity

    monkeypatch.setattr(auth, "context", revoke_before_query)
    monkeypatch.setattr(usage, "read_members", lambda *a, **kw: pytest.fail("撤权后不可读取团队明细"))
    monkeypatch.setattr(usage, "read_uploads", lambda *a, **kw: pytest.fail("会话撤销后不可读取个人明细"))
    assert client.post(MEMBERS, json=PERIOD).status_code == 403
    assert client.post(UPLOADS, json=PERIOD).status_code == 401
