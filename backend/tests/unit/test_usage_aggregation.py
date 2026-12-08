from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import func, select

from app.db.database import Database
from app.db.models import UsageCoverage, UsageUpload, User
from app.errors import AppError
from app.services.usage import read_dashboard, record_activity, record_project, record_search, record_upload, recover_searches


def utc(hour: int, minute: int = 0, day: int = 7) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


@pytest.fixture
def accounts(database: Database) -> tuple[int, int]:
    with database.session() as db:
        db.get(UsageCoverage, 1).started_at = utc(16, day=5)  # 北京时间 6 日零点
        staff = User(username="员工甲")
        bot = User(username="运行验收")
        db.add_all([staff, bot])
        db.flush()
        return staff.id, bot.id


def test_day_boundaries_dedup_and_attribution(database: Database, accounts: tuple[int, int]) -> None:
    before, after = utc(15, 59), utc(16)
    staff, bot = accounts
    with database.session() as db:
        record_activity(db, staff, now=before)
        record_upload(db, staff, "B1", "files/9.png", "sha1", 111, "new", now=before)
        record_search(db, staff, "same", "quick", "pending", now=before)
        # 重复请求跨日及多种顺序返回，首次日期、成功状态保持一致。
        record_upload(db, staff, "B1", "files/9.png", "sha1", 111, "new", now=after)
        record_search(db, staff, "same", "quick", "failed", now=after)
        record_search(db, staff, "same", "quick", "zero", now=after)
        record_search(db, staff, "same", "quick", "failed", now=after)
        record_search(db, staff, "same", "quick", "pending", now=after)
        record_project(db, staff, 99, now=after)
        record_project(db, staff, 99, now=after)
        record_search(db, bot, "same", "semantic", "results", now=after)
        record_upload(db, bot, "B1", "files/10.png", "sha1", 555, "extra", now=after)
        record_project(db, bot, 100, now=after)
        report = read_dashboard(db, excluded_usernames=["运行验收"], now=after)
        assert (report["today"], report["timezone"]) == ("2026-12-08", "Asia/Shanghai")
        assert len(report["days"]) == 7
        first_full, yesterday, today = report["days"][-3:]
        assert first_full["status"] == "complete" and first_full["active"] == 0
        assert (yesterday["active"], yesterday["files"], yesterday["new_files"], yesterday["bytes"]) == (1, 1, 1, 111)
        assert (yesterday["quick"], yesterday["searches"], yesterday["zero"], yesterday["failed"], yesterday["pending"]) == (1, 1, 1, 0, 0)
        assert (today["status"], today["projects"], today["active"], today["searches"], today["bytes"]) == ("live", 1, 0, 0, 0)
        both = read_dashboard(db, now=after)["days"][-1]
        assert (both["active"], both["projects"], both["extra_files"], both["bytes"], both["semantic"]) == (1, 2, 1, 555, 1)


def test_first_day_coverage_and_successful_replacements(database: Database, accounts: tuple[int, int]) -> None:
    staff, _ = accounts
    with database.session() as db:
        db.get(UsageCoverage, 1).started_at = utc(15, 0)
        record_upload(db, staff, "B1", "files/2.png", "first", 200, "main", now=utc(15, 12))
        record_upload(db, staff, "B1", "files/2.png", "second", 300, "main", now=utc(15, 14))
        record_search(db, staff, "slow", "semantic", "pending", now=utc(15, 16))
        record_search(db, staff, "error", "quick", "failed", now=utc(15, 18))
        report = read_dashboard(db, selected_date=date(2026, 12, 7), days=30, now=utc(16, 1))
        rows = report["days"]
        assert len(rows) == 30
        assert report["coverage_started_at"].startswith("2026-12-07T23:00")
        assert all(r["status"] == "unavailable" and r["active"] is None and r["files"] is None for r in rows[:-1])
        assert rows[-1]["status"] == "partial"
        assert (rows[-1]["active"], rows[-1]["main_files"], rows[-1]["bytes"]) == (1, 2, 500)
        assert (rows[-1]["searches"], rows[-1]["failed"], rows[-1]["pending"], rows[-1]["zero"]) == (2, 1, 1, 0)
        for selected, count in [(date(2026, 12, 9), 7), (None, 10000)]:
            with pytest.raises(AppError) as error:
                read_dashboard(db, selected_date=selected, days=count, now=utc(16))
            assert error.value.status_code == 422


def test_concurrent_replays_and_rollback(database: Database, accounts: tuple[int, int]) -> None:
    staff, _ = accounts

    def send_again(_: int) -> None:
        with database.session() as db:
            record_upload(db, staff, "B1", "files/7.png", "same", 1000, "extra", now=utc(15))
            record_search(db, staff, "q1", "quick", "pending", now=utc(15))
            record_search(db, staff, "q1", "quick", "results", now=utc(15))

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(send_again, range(8)))

    with pytest.raises(RuntimeError), database.session() as db:
        record_upload(db, staff, "B1", "files/8.png", "same", 1000, "extra", now=utc(15))
        record_project(db, staff, 12, now=utc(15))
        raise RuntimeError("模拟业务事务回滚")
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(UsageUpload)) == 1
        row = read_dashboard(db, now=utc(15, 1))["days"][-1]
        assert (row["extra_files"], row["active"], row["searches"], row["quick"], row["pending"], row["projects"]) == (1, 1, 1, 1, 0, 0)


def test_recovery_and_upload_logical_keys(database: Database, accounts: tuple[int, int]) -> None:
    staff, _ = accounts
    with database.session() as db:
        record_search(db, staff, "interrupted", "quick", "pending", now=utc(15))
        record_search(db, staff, "completed", "semantic", "zero", now=utc(15))
        assert recover_searches(db) == 1
        assert recover_searches(db) == 0
        record_upload(db, staff, "B1", "folder/FILE.png", "same", 20, "new", now=utc(15))
        record_upload(db, staff, "B1", "folder/file.png", "same", 20, "new", now=utc(15))
        record_upload(db, staff, "B2", "folder/file.png", "same", 20, "new", now=utc(15))
        row = read_dashboard(db, now=utc(15))["days"][-1]
        assert (row["files"], row["bytes"], row["pending"], row["zero"], row["failed"]) == (2, 40, 0, 1, 1)
        record_search(db, staff, "interrupted", "quick", "results", now=utc(17))
        previous = read_dashboard(db, now=utc(17))["days"][-2]
        assert (previous["searches"], previous["failed"], previous["zero"]) == (2, 0, 1)
