"""使用隔离 SQLite，覆盖看板事实与日志的统计边界。"""
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.config import ReviewConfig
from app.db.models import (AccessLog, AiCall, Batch, Job, Oplog, Project, ReviewRound, ReviewSnapshot,
                           SearchLog, UsageCoverage, User, UserSession)
from app.services.briefings.stats import collect
from app.services.usage import record_activity, record_project, record_search, record_upload

# 北京时间 3 月 2 日 00:00（周一）。
START = datetime(2026, 3, 1, 16, tzinfo=timezone.utc)
DAY = date(2026, 3, 2)
LATER = START + timedelta(days=3, hours=1)


@pytest.fixture
def dataset(database):
    with database.session() as db:
        db.get(UsageCoverage, 1).started_at = START - timedelta(days=100)
        staff, bot = User(username="staff", display_name="设计甲"), User(username="排除账号乙")
        db.add_all([staff, bot])
        db.flush()
        yield db, staff.id, bot.id


def report(db, start=DAY, end=DAY, now=LATER, review=None):
    result = collect(db, start, end, ["排除账号乙"], now=now, review=review or ReviewConfig())
    json.dumps(result, allow_nan=False)
    sections = {row["key"]: row for row in result["sections"]}
    assert len(sections) == 9
    assert {row["section"] for row in result["metrics"]} == set(sections)
    for section in sections.values():
        assert all(len(row) == len(section["columns"]) for row in section["rows"])
    return result


def metrics(result, field="value"):
    return {item["key"]: item[field] for item in result["metrics"]}


def rows(result, key):
    return next(item["rows"] for item in result["sections"] if item["key"] == key)


def test_dashboard_facts_distinct_users_and_projects_with_exclusions(dataset):
    db, staff, bot = dataset
    project = Project(project_code="P2026-1234", company_name="公司甲", project_name="杯礼", won="self_developed",
                      folder_name="P2026-1234-公司甲-杯礼")
    db.add(project)
    db.flush()
    record_activity(db, staff, now=START - timedelta(seconds=1))
    record_upload(db, staff, "B1", "内部目录/杯.png", "a", 30, "new", folder_name=project.folder_name, now=START)
    record_upload(db, staff, "B1", "内部目录/杯.PNG", "a", 30, "new", now=START)
    record_upload(db, staff, "B1", "内部目录/杯.png", "b", 31, "new", folder_name=project.folder_name, now=START)
    record_upload(db, staff, "B2", "D:/保密/图片.png", "c", 10, "extra", now=START)
    record_upload(db, bot, "B3", "保密/勿显示.png", "d", 800, "extra", now=START)
    record_project(db, staff, project.id, now=START)
    record_project(db, bot, project.id, now=START)
    record_project(db, staff, 9999, now=START)
    record_search(db, staff, "query", "quick", "failed", now=START)
    record_search(db, staff, "query", "quick", "zero", now=START)
    record_search(db, staff, "query2", "semantic", "pending", now=START + timedelta(days=1))
    record_search(db, bot, "query3", "semantic", "results", now=START)
    result = report(db, end=DAY + timedelta(days=1))
    current = metrics(result)
    assert result["coverage"] == "complete"
    assert list(current)[:4] == ["active", "files", "projects", "searches"]
    assert (current["active"], current["uploaders"], current["files"], current["bytes"]) == (1, 1, 3, 71)
    assert (current["new_files"], current["extra_files"], current["main_files"]) == (2, 1, 0)
    assert (current["projects"], current["self_projects"]) == (2, 1)
    assert (current["searches"], current["zero"], current["failed"], current["pending"]) == (2, 1, 0, 1)
    assert (current["quick"], current["semantic"]) == (1, 1)
    assert metrics(result, "previous")["active"] == 1
    assert metrics(result, "previous")["files"] == 0
    assert rows(result, "activity") == [["设计甲", 2, 3, 2, 2]]
    assert rows(result, "uploads")[0] == ["设计甲", "P2026-1234 · 杯礼", "B1", "新项目", 2, "杯.png"]
    assert ["自研项目", 1, 1] in rows(result, "projects")
    assert ["未关联", 1, 1] in rows(result, "projects")
    assert not any(value in str(result) for value in ("内部目录", "保密", "排除账号乙", "勿显示"))
    assert not any(value in str(result["metrics"]) for value in ("设计甲", "杯礼", "B1"))


def test_calendar_month_comparison_and_incomplete_coverage(dataset):
    db, staff, _ = dataset
    record_upload(db, staff, "B1", "1", "f", 10, "main", now=datetime(2026, 1, 31, tzinfo=timezone.utc))
    record_upload(db, staff, "B2", "1", "f", 10, "main", now=datetime(2026, 2, 1, tzinfo=timezone.utc))
    record_upload(db, staff, "B3", "1", "f", 10, "main", now=START)
    month = report(db, date(2026, 3, 1), date(2026, 3, 31), now=START + timedelta(days=31))
    assert metrics(month, "previous")["files"] == metrics(month)["files"] == 1
    assert "2026-02-01 至 2026-02-28" in str(month["notes"])
    coverage = db.get(UsageCoverage, 1)
    coverage.started_at = START
    full = report(db)
    assert full["coverage"] == "complete" and metrics(full)["files"] == 1
    assert set(metrics(full, "previous").values()) == {None}
    live = report(db, now=START + timedelta(hours=6))
    assert live["coverage"] == "partial" and "尚未结束" in str(live["notes"])
    assert set(metrics(live, "previous").values()) == {None}
    coverage.started_at = START + timedelta(minutes=1)
    assert report(db)["coverage"] == "partial"
    coverage.started_at = START + timedelta(days=1)
    absent = report(db)
    assert absent["coverage"] == "unavailable" and set(metrics(absent).values()) == {None}
    assert not any(section["rows"] for section in absent["sections"])
    with pytest.raises(ValueError):
        report(db, now=START - timedelta(seconds=1))


def test_reviews_and_workday_snapshot(dataset):
    db, staff, bot = dataset
    batch = Batch(batch_no="B1", project_code="P1", kind="ingest", status="待终审", temp_path="内部",
                  owner_id=staff, uploader_id=staff, won=True, payload={"stage_since": START.isoformat()})
    db.add(batch)
    db.flush()
    for i, (stage, decision, reviewer) in enumerate([("first", "reject", staff), ("final", "reject", staff),
                                                     ("first", "pass", staff), ("final", "pass", bot)], 1):
        snapshot = ReviewSnapshot(batch_id=batch.id, round=i, submitted_by=staff, content={}, digest="f" * 64)
        db.add(snapshot)
        db.flush()
        db.add(ReviewRound(batch_id=batch.id, snapshot_id=snapshot.id, round=i, stage=stage, decision=decision,
                           reviewer_id=reviewer, claimed_at=START - timedelta(hours=i), decided_at=START,
                           comment="私密意见，请修复商品标签"))
    result = report(db)
    current = metrics(result)
    assert (current["first_reviews"], current["final_reviews"], current["approved"], current["rejected"]) == (2, 1, 1, 2)
    assert (current["reject_rate"], current["repeated_rejections"], current["review_hours"]) == (66.7, 1, 2.0)
    assert (current["waiting"], current["overdue"]) == (1, 1)
    assert metrics(result, "previous")["waiting"] is None and metrics(result, "previous")["review_hours"] is None
    assert rows(result, "quality") == [["商品与标签", 1, 1, 1]]
    assert "私密意见" not in str(result)
    review = ReviewConfig(calendar_overrides={DAY + timedelta(days=1): "holiday"})
    assert metrics(report(db, review=review))["overdue"] == 0


def test_search_terms_respect_privacy_and_intent_ids(dataset):
    db, staff, bot = dataset
    for user, intent, term, candidates, threshold in [(staff, "a", "旧结果", 0, 0), (staff, "a", "户外运动", 1, 50),
                (staff, "b", "户外运动", 1, 70), (staff, "c", "茶叶", 0, 0), (bot, "d", "排除词", 1, 30),
                (staff, "e", "[已省略]礼盒", 0, 0), (staff, "f", "电话13800001111", 0, 0)]:
        record_search(db, user, intent, "semantic", "results" if candidates else "zero", now=START)
        db.add(SearchLog(ts=START, user_id=user, query=term, duration_ms=50, result_count=candidates,
                         mode="semantic", parsed={"v21": {"intent_id": intent, "candidates": candidates,
                                                          "threshold": threshold}}, ai_usage=[], warnings=[], targets={}))
    result = report(db)
    assert metrics(result)["low"] == 1
    assert ["热搜", "户外运动", 2] in rows(result, "search")
    assert ["低匹配", "户外运动", 1] in rows(result, "search")
    assert ["零结果", "茶叶", 1] in rows(result, "search")
    assert not any(value in str(result) for value in ("旧结果", "排除词", "已省略", "13800001111"))
    assert "户外运动" not in str(result["metrics"])


def test_system_access_and_sensitive_log_boundaries(dataset):
    db, staff, bot = dataset
    login = UserSession(token_hash="x", user_id=staff, client_host="private", expires_at=LATER)
    db.add(login)
    db.flush()
    for index, (kind, delivery) in enumerate((("preview", None), ("nas_download", "interrupted"),
                                              ("supplement_preview", None), ("download", "sent"))):
        db.add(AccessLog(user_id=staff, session_id=login.id, ts=START, kind=kind, logical_id=str(index), target_id=0,
                         target_path="私密地址", outcome="allowed", delivery=delivery, client_host="private"))
    for action, who in (("修改角色", bot), ("其他动作", staff)):
        db.add(Oplog(user_id=who, role="admin", ts=START, action=action, object_type="user", client_host="private",
                     result="成功", after={"test": "内部内容"}))
    for delta in (-1, 0, 86400):
        when = START + timedelta(seconds=delta)
        db.add(AiCall(created_at=when, kind="item", model="内部模型", duration_ms=40, success=False,
                      total_tokens=35, error="内部错误"))
        db.add(Job(kind="backup", payload={"private": "内容"}, finished_at=when, status="failed", error="内部错误"))
    result = report(db)
    m = metrics(result)
    assert (m["previews"], m["downloads"], m["interrupted"]) == (1, 2, 1)
    assert (m["sensitive"], m["high"], m["sensitive_failed"]) == (1, 1, 0)
    assert (m["ai_calls"], m["ai_failed"], m["tokens"], m["jobs_failed"]) == (1, 1, 35, 1)
    assert metrics(result, "previous")["ai_failed"] == 1
    assert rows(result, "sensitive")[0][1] == "排除账号乙"
    assert not any(value in str(result) for value in ("私密地址", "内部内容", "内部模型", "内部错误", "private"))


def test_admin_tables_are_bounded_without_truncating_totals_or_n_plus_one(dataset):
    db, _, _ = dataset
    connection = db.connection()

    def snapshot():
        queries = []

        def track(*args):
            queries.append(args[2])

        event.listen(connection, "before_cursor_execute", track)
        try:
            result = report(db)
        finally:
            event.remove(connection, "before_cursor_execute", track)
        return result, len(queries)

    empty, before = snapshot()
    assert metrics(empty)["active"] == 0 and metrics(empty)["review_hours"] is None
    for index in range(30):
        staff = User(username=f"员工{index}")
        db.add(staff)
        db.flush()
        record_upload(db, staff.id, f"B{index}", "图.png", "f", 100, "main", now=START)
        db.add(Oplog(user_id=staff.id, role="admin", ts=START, action="修改角色",
                     object_type="user", client_host="private", result="成功"))
    db.flush()
    populated, after = snapshot()
    assert after == before
    for key in ("activity", "uploads", "sensitive"):
        assert len(rows(populated, key)) == 12
    for key in ("active", "files", "sensitive"):
        assert metrics(populated)[key] == 30


def test_member_login_successes_only_cst_same_display_names_and_redaction(dataset):
    db, staff, bot = dataset
    second = User(username="staff2", display_name="设计甲")
    db.add(second)
    db.flush()
    for uid, outcome, minute in ((staff, "成功", -1), (staff, "成功", 0), (staff, "失败", 1),
                                (second.id, "成功", 60), (staff, "成功", 1439),
                                (staff, "成功", 1440), (bot, "成功", 45)):
        db.add(Oplog(user_id=uid, ts=START + timedelta(minutes=minute), action="登录", role="uploader",
                     object_type="user", result=outcome, client_host="本机"))
    for key, query in enumerate(("红色杯子", "密钥=FAKE", "https://test.invalid", "[已省略]", "123@abc.cn",
                                 "令牌：保密", "13800001111", "**@所有人**", "例子\n- 伪造", "D:/保密/示例")):
        record_search(db, staff, str(key), "semantic", "results", now=START)
        db.add(SearchLog(user_id=staff, ts=START, duration_ms=10, result_count=4, mode="semantic",
                         query=query, parsed={"v21": {"intent_id": str(key)}}, ai_usage=[], warnings=[], targets={}))
    # 同一 intent_id 也不能跨人、跨模式串词。
    record_search(db, second.id, "0", "quick", "zero", now=START)
    db.add(SearchLog(user_id=second.id, ts=START, duration_ms=1, result_count=0, mode="semantic",
                     query="其他模式", parsed={"v21": {"intent_id": "0"}}, ai_usage=[], warnings=[], targets={}))
    db.flush()
    data = report(db)
    assert metrics(data)["logins"] == 3
    first, other = data["people"]
    assert first["name"] != other["name"]
    assert all(p["name"].startswith("设计甲") for p in data["people"])
    login, search = first["actions"]
    assert login["count"] == 2 and login["details"] == ["03-02 23:59", "03-02 00:00"]
    assert search["count"] == 10 and "AI「红色杯子」 · 首屏返回 4 项结果" in str(search)
    assert "词未记录" in str(other) and "红色杯子" not in str(other)
    assert not any(term in str(data["people"]) for term in ("本机", "其他模式", "FAKE", "https", "13800001111",
                                                           "123@", "保密", "已省略", "伪造", "所有人"))


def test_member_digest_retains_all_people_and_bounded_ding_message(dataset):
    from app.db.models import Briefing
    from app.services.briefings.presentation import preview

    db, staff, _ = dataset
    for i in range(30):
        record_upload(db, staff, str(i), f"图{i}.png", "f", 10, "new", now=START + timedelta(seconds=i))
    for i in range(110):
        person = User(username=f"成员甲{i}")
        db.add(person)
        db.flush()
        record_upload(db, person.id, f"批次{i}", "样例.pdf", "f", 10, "new", now=START)
    data = report(db)
    assert len(data["people"]) == 111
    first = data["people"][0]["actions"][0]
    assert first["count"] == 30 and len(first["details"]) == 12
    data.update(ding_people=True, summary="本期统计")
    briefing = Briefing(title="月度运营简报", kind="monthly", mode="local")
    link = "https://example.invalid/reports?id=1"
    rendered = preview(briefing, data, link)
    assert "设计甲" in rendered and "上传30个文件" in rendered and "另有" in rendered
    assert len(rendered.encode()) <= 3500 and rendered.endswith(f"]({link})")
    data.pop("ding_people")
    assert "设计甲" not in preview(briefing, data, link)
