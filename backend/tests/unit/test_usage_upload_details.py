"""明细必须可以和原统计核对，且不能将后来的文件、责任人或时间当成历史记录。"""
from datetime import date, datetime, timezone
from hashlib import sha256

from alembic import command
from alembic.config import Config

from app.db.database import BACKEND_DIR, Database
from app.db.models import Batch, BatchFile, User
from app.services.usage import CST, record_upload
from app.services.usage.uploads import read_uploads


DAY = date(2026, 12, 8)
MIDNIGHT = datetime(2026, 12, 7, 16, tzinfo=timezone.utc)


def test_snapshots_de_duplicate_track_actual_actor_and_keep_replacements(database: Database) -> None:
    with database.session() as session:
        alice = User(username="alice", display_name="设计甲")
        bob = User(username="bob", display_name="设计乙")
        session.add_all([alice, bob])
        session.flush()
        batch = Batch(batch_no="B1", project_code="P1", kind="ingest", status="待核对", owner_id=bob.id,
                      uploader_id=alice.id, temp_path="机密临时目录", won=True,
                      payload={"folder_name": "P1_公司_原项目", "upload_token_hash": "机密令牌"})
        session.add(batch)
        session.flush()
        record_upload(session, alice.id, "B1", "单品/封面.JPG", "first", 100, "new",
                      folder_name="P1_公司_原项目", now=MIDNIGHT)
        # 后续改名、重复完成及另一名责任人重新追加主图都不能覆盖首笔上传。
        batch.payload = {"folder_name": "P1_公司_新项目"}
        batch.status = "已入库"
        later = datetime(2026, 12, 8, 22, tzinfo=CST)
        record_upload(session, bob.id, "B1", "单品/封面.jpg", "first", 100, "main",
                      folder_name="P1_公司_新项目", now=later)
        record_upload(session, bob.id, "B1", "单品/封面.jpg", "second", 120, "main",
                      folder_name="P1_公司_新项目", now=later)
        report = read_uploads(session, DAY, DAY, page_size=1)
        assert (report["total"], report["bytes"], report["batches"], report["users"]) == (2, 220, 1, 2)
        assert (report["new_files"], report["extra_files"], report["main_files"]) == (1, 0, 1)
        assert (report["unknown_files"], report["untimed_files"]) == (0, 0)
        assert [row["username"] for row in report["people"]] == ["bob", "alice"]
        assert report["items"][0]["uploaded_at"] == later
        assert report["items"][0]["user_id"] == bob.id
        previous = read_uploads(session, DAY, DAY, page=2, page_size=1)
        assert previous["items"] == [{
            "day": DAY, "uploaded_at": datetime(2026, 12, 8, 0, tzinfo=CST), "size": 100,
            "user_id": alice.id, "username": "alice", "display_name": "设计甲", "category": "new",
            "batch_id": batch.id, "batch_no": "B1", "batch_status": "已入库", "project_code": "P1",
            "company_name": "公司", "project_name": "原项目", "rel_path": "单品/封面.JPG", "file_name": "封面.JPG",
        }]
        assert "机密" not in str(previous)
        assert not read_uploads(session, date(2026, 12, 7), date(2026, 12, 7))["total"]


def test_upload_filters_apply_to_totals_and_people_without_wildcards(database: Database) -> None:
    with database.session() as session:
        alice, bob = User(username="alice", display_name="甲组"), User(username="bob")
        session.add_all([alice, bob])
        session.flush()
        for user, name, batch_no, category in ((alice, "a_100%.png", "B123", "extra"),
                                                (alice, "ax1000.png", "B456", "new"),
                                                (bob, "a_100%.png", "B789", "extra")):
            record_upload(session, user.id, batch_no, name, "fp", 8, category,
                          folder_name="P1_春晓_客户礼品", now=MIDNIGHT)

        for query in ("100%", "a_", "B123", "100%.PNG"):
            result = read_uploads(session, DAY, DAY, q=query, excluded_usernames=["bob"])
            assert (result["total"], result["bytes"], result["users"], result["batches"]) == (1, 8, 1, 1)
            assert result["people"][0]["username"] == "alice"
            assert result["items"][0]["file_name"] == "a_100%.png"
        for query in ("ALICE", "甲组", "B", "春晓", "客户礼品", "p1", ""):
            own = read_uploads(session, DAY, DAY, q=query, user_id=alice.id, category="extra")
            assert (own["total"], own["extra_files"], own["new_files"]) == (1, 1, 0)
            assert [row["username"] for row in own["people"]] == ["alice"]
        empty = read_uploads(session, DAY, DAY, q="甲组", user_id=bob.id)
        assert empty["items"] == empty["people"] == []
        assert empty["total"] == empty["users"] == empty["bytes"] == empty["batches"] == 0
        assert read_uploads(session, DAY, DAY, user_id=bob.id, excluded_usernames=["bob"])["total"] == 0


def test_invalid_relative_paths_never_leave_usage_details(database: Database) -> None:
    with database.session() as session:
        actor = User(username="staff")
        session.add(actor)
        session.flush()
        for path in ("C:\\NAS\\机密", "../机密", "//nas/机密", "/private/机密"):
            record_upload(session, actor.id, "B1", path, "fp", 1, "new", folder_name="P1_公司_/机密", now=MIDNIGHT)
        report = read_uploads(session, DAY, DAY)
        assert report["total"] == 4 and "机密" not in str(report)
        assert all(not row["rel_path"] and not row["file_name"] for row in report["items"])


def test_migration_only_recovers_matching_manifests_without_fake_times(tmp_path) -> None:
    db = Database(tmp_path / "data")
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    try:
        with db.engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "0030_usage_dashboard")
        with db.session() as session:
            actor = User(username="original")
            session.add(actor)
            session.flush()
            batch = Batch(batch_no="B1", project_code="P1", kind="ingest", status="已入库", owner_id=actor.id,
                          uploader_id=actor.id, temp_path="保密", won=True, payload={"folder_name": "P1_原企业_礼盒"})
            session.add(batch)
            session.flush()
            session.add(BatchFile(batch_id=batch.id, rel_path="单品/Logo.PNG", size=51, mtime=9, fingerprint="match"))
            for number, digest, size in (("B1", "match", 51), ("B1", "replaced", 25), ("B2", "match", 51)):
                key = sha256((number + "\0单品/logo.png").encode()).hexdigest()
                session.connection().exec_driver_sql(
                    "INSERT INTO usage_uploads(file_key,fingerprint,user_id,day,category,size) VALUES(?,?,?,?,?,?)",
                    (key, digest, actor.id, DAY.isoformat(), "new", size))
        db.migrate()
        with db.session() as session:
            report = read_uploads(session, DAY, DAY)
            assert report["total"] == report["untimed_files"] == 3
            assert (report["unknown_files"], report["batches"], report["bytes"]) == (2, 1, 127)
            assert all(item["uploaded_at"] is None for item in report["items"])
            matched = [item for item in report["items"] if item["batch_no"]]
            assert len(matched) == 1
            assert (matched[0]["file_name"], matched[0]["project_name"]) == ("Logo.PNG", "礼盒")
            assert read_uploads(session, DAY, DAY, q="原企业")["total"] == 1
            columns = session.connection().exec_driver_sql("PRAGMA index_info(ix_oplog_ts)").fetchall()
            assert [c.name for c in columns] == ["ts"]
    finally:
        db.close()
