"""敏感操作按已落库的业务事件展示，常规请求、日志正文和文件路径不进入看板。"""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.db.models import AccessLog, Oplog, User, UserSession
from app.schemas.usage import SensitiveEvents
from app.services.usage.sensitive import read_sensitive

DAY = date(2026, 12, 8)
MIDNIGHT = datetime(2026, 12, 7, 16, tzinfo=timezone.utc)
PRIVATE = "secret-nas-key"


@pytest.fixture
def db(database):
    with database.session() as session:
        session.add_all([User(id=1, username="operator", display_name="甲"),
                         User(id=2, username="other_operator")])
        session.flush()
        yield session


def event(db, action, kind="settings", oid=None, *, result="成功", before=None, after=None, actor=1,
          role="admin", ts=MIDNIGHT):
    row = Oplog(user_id=actor, role=role, action=action, object_type=kind, object_id=oid,
                ts=ts, client_host="192.168.56.24", before=before, after=after, result=result)
    db.add(row)
    db.flush()
    return row.id


def report(db, **kwargs):
    data = read_sensitive(db, DAY, DAY, **kwargs)
    wire = SensitiveEvents.model_validate(data).model_dump_json()
    assert PRIVATE not in wire and "192.168.56.24" not in wire
    return data


def test_date_filters_pagination_and_immutable_source(db):
    event(db, "修改角色", ts=MIDNIGHT - timedelta(microseconds=1))
    event(db, "修改角色", ts=MIDNIGHT + timedelta(days=1))
    first = event(db, "修改角色", "user", "2", before={"roles": ["admin"], "enabled": True},
                  after={"enabled": False, "roles": [PRIVATE]})
    second = event(db, "修改功能开关", "settings", "feature_flags", after={
        "flags": {"nas.download": False, PRIVATE: True}, "reason": PRIVATE})
    third = event(db, "保存企业行业对照表请求", result="失败", actor=2,
                  after={"message": PRIVATE, "code": "company_map_changed"})
    event(db, "智能检索", "search", PRIVATE, after={"query": PRIVATE})
    event(db, "预览文件", "file", "3")
    event(db, "登录", "user", "1")
    page = report(db, page_size=2)
    assert (page["total"], page["high"], page["failed"]) == (3, 2, 1)
    assert [item["id"] for item in page["items"]] == [third, second]
    assert page["items"][0]["summary"] == "对照表版本已变化，本次修改未写入"
    assert page["items"][1]["summary"] == "暂停实时下载"
    item = report(db, page=2, page_size=2)["items"][0]
    assert item["id"] == first and item["target"] == "账号 #2 · other_operator"
    assert item["ts"].isoformat() == "2026-12-08T00:00:00+08:00"
    assert "停用账号" in item["summary"] and "移除管理员权限" in item["summary"]
    assert report(db, category="config", level="normal", user_id=2)["total"] == 1
    assert report(db, category="config", level="high", result="failed")["total"] == 0
    for q in ("#2", "2", "角色"):
        assert report(db, q=q)["items"][0]["id"] == first
    assert report(db, q="甲")["total"] == 2
    assert report(db, q="OPERATOR")["total"] == 3
    assert report(db, q="_")["total"] == 1
    assert report(db, q="%")["total"] == 0
    assert report(db, q=PRIVATE)["total"] == 0
    assert report(db, page=4, page_size=1)["items"] == []
    assert db.scalar(select(func.count()).select_from(Oplog)) == 8


def test_request_replay_is_not_a_second_sensitive_operation(db):
    for status in ("已受理", "已处理", "重复请求"):
        event(db, "修改账号角色请求", result=status)
    event(db, "修改角色", "user", "2")
    event(db, "修改账号角色请求", result="失败", after={"message": PRIVATE})
    start = event(db, "执行临时区清理请求", "cleanup", "5", result="已受理")
    event(db, "确认临时区清理", "cleanup", "5")
    event(db, "临时区清理中断", "cleanup", "5", result="失败",
          after={"entries": [PRIVATE], "deleted_files": 3, "deleted_directories": 2})
    event(db, "执行临时区清理请求", "cleanup", "5", result="失败", after={"receipt_id": start})
    retry = event(db, "执行临时区清理请求", "cleanup", "5", result="已受理")
    event(db, "执行临时区清理请求", "cleanup", "5", result="失败", after={"receipt_id": retry})
    data = report(db)
    assert data["total"] == 4 and data["failed"] == 3
    assert data["items"][1]["summary"] == "已清理 3 个文件、2 个子目录"
    assert report(db, category="access", result="success")["total"] == 1


def test_failed_login_is_never_attributed_to_the_account(db):
    event(db, "登录", "user", "1", result="失败", role="anonymous")
    event(db, "修改账号角色请求", result="未受理", actor=None, role="anonymous")
    event(db, "备份验证通过", "backup", "42", role="system", actor=None, after={"name": PRIVATE})
    assert report(db, user_id=1)["total"] == report(db, q="operator")["total"] == 0
    rows = report(db)["items"]
    assert rows[0]["display_name"] == "系统"
    for row in rows[1:]:
        assert row["display_name"] == "身份未核实" and row["result"] == "failed"
        assert row["username"] is None and row["user_id"] is None


def test_nas_delivery_uses_access_log_and_download_authorization_is_not_completion(db):
    db.add(UserSession(id=1, user_id=1, client_host=PRIVATE, token_hash=PRIVATE, expires_at=MIDNIGHT))
    db.flush()
    for number, delivery in enumerate(("sent", "sending", "interrupted", "partial"), start=1):
        db.add(AccessLog(id=number, user_id=1, session_id=1, kind="nas_download", logical_id=str(number),
                         target_id=0, target_path=PRIVATE, outcome="allowed", delivery=delivery, client_host=PRIVATE))
        event(db, "NAS 文件下载", "nas_file", str(number), result="开始", after={"path": PRIVATE})
    event(db, "下载文件", "file", "1", after={"outcome": "allowed"})
    event(db, "下载文件", "file", "2", result="异常", after={"outcome": "warning"})
    event(db, "下载文件", "file", "3", result="异常", after={"outcome": "nas_permission_denied"})
    assert [item["result_label"] for item in report(db)["items"]] == [
        "异常", "警告放行", "已放行", "部分发送", "中断", "已开始", "已发送"]
    assert report(db, result="pending")["total"] == 2
    assert report(db, result="failed")["total"] == 2
    assert report(db, result="success", q="NAS")["total"] == 1


def test_summaries_use_only_allowlisted_fields(db):
    event(db, "修改企业行业对照表", "company_map", before={"companies": [{"id": 1, "name": PRIVATE}]},
          after={"companies": [{"id": 2}], "deleted_company_ids": [1]})
    event(db, "修改 AI 设置", oid=PRIVATE, after={"base_url": PRIVATE, "api_key_enc": PRIVATE})
    event(db, "发布入库后操作", "batch", "7", after={"path": PRIVATE, "kind": "purge"})
    event(db, "导出操作日志", "oplog", after={"rows": 22, "reason": PRIVATE})
    event(db, "导出使用日报", "usage", after={"end": "2026-12-08", "days": 7})
    event(db, "导出搜索日志", "search_log", after={"rows": 5, "q": PRIVATE})
    event(db, "修改功能开关", oid=PRIVATE, after={"flags": [PRIVATE]})
    event(db, "未知" + PRIVATE, PRIVATE, PRIVATE)
    data = report(db)
    assert data["high"] == 6
    assert [row["summary"] for row in data["items"]] == [
        "已更新功能开关", "已生成 5 条未点击的搜索记录", "已生成截至 2026-12-08 的 7 天使用日报",
        "已生成 22 条操作日志", "已发布资产变更（物理删除）", "更新了接口地址", "企业新增 1、删除 1"]
    assert report(db, q=PRIVATE)["items"] == []


def test_backup_and_recovery_task_results_exclude_routine_jobs(db):
    event(db, "手动触发维护", "job", "1", after={"kind": "backup"})
    event(db, "手动触发维护", "job", "2", after={"kind": "inspection"})
    event(db, "执行维护任务请求", "maintenance", "inspection", result="失败")
    event(db, "执行维护任务请求", "maintenance", "backup", result="失败")
    event(db, "请求资产恢复操作", "job", "3", after={"action": "apply"})
    for kind in ("backup", "thumb", "asset_recovery_apply", "postop", "ai_tag_batch"):
        event(db, "任务执行失败", "job", "3", role="system", actor=None, result="失败",
              after={"kind": kind, "error": PRIVATE})
    data = report(db, category="recovery")
    assert data["total"] == 5 and data["failed"] == 3
    assert [item["result_label"] for item in data["items"]] == ["失败", "失败", "已提交", "失败", "已提交"]
    assert "应用恢复计划" in data["items"][2]["summary"]
