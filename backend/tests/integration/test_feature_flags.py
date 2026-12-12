from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import DevUser, FeatureControlConfig, Settings
from app.db.models import BackupRecord, Job, Oplog, Setting, User, UserSession, utcnow
from app.main import create_app
from app.services.auth.service import COOKIE_NAME, token_hash
from app.services.features import KEY, FeatureFlags
from app.services.jobs import JobQueue
from app.services.maintenance.settings import CST, PUBLICATION_BACKUP_PENDING
from app.services.nas.factory import create_session_pool
from test_upload import body, chunk, create, finish

CONTROL = "/api/admin/feature-flags"


def login(client: TestClient, username: str):
    client.cookies.clear()
    return client.post("/api/auth/login", json={"username": username, "password": "dev-password"})


def save(client: TestClient, changes: dict, revision: int = 0):
    return client.patch(CONTROL, json={"changes": changes, "revision": revision, "reason": "隔离验收"})


@pytest.fixture
def client(settings: Settings, tmp_path: Path):
    settings.paths.dev_nas_dir = tmp_path / "nas"
    settings.feature_control = FeatureControlConfig(user_id=1, username="wang")
    settings.bootstrap_admin = "wang"
    settings.dev_users = [
        DevUser(username=name, password="dev-password", permissions={"temp": "write", "formal": "read"})
        for name in ("wang", "yang", "admin")
    ]
    with TestClient(create_app(settings, log_dir=tmp_path / "logs")) as test:
        assert login(test, "wang").json()["can_manage_features"]
        with test.app.state.database.session() as session:
            session.get(User, 1).display_name = "王成源"
            session.add(User(username="admin", display_name="王成源", roles=["admin"], enabled=True))
        test.app.state.upload.chunk_bytes = 4
        yield test


def test_exclusive_owner_on_all_endpoints(client):
    payload = {"revision": 0, "changes": {"search.quick": False}, "reason": "测试"}
    token = client.cookies[COOKIE_NAME]
    controlled = ("GET", "POST", "PATCH")
    for username in ("admin", "yang"):
        assert not login(client, username).json()["can_manage_features"]
        for method in controlled:
            url = CONTROL + "/preview" if method == "POST" else CONTROL
            data = {"json": {key: value for key, value in payload.items() if key != "reason" or method == "PATCH"}} if method != "GET" else {}
            assert client.request(method, url, **data).status_code == 403
    with client.app.state.database.session() as session:
        session.scalar(select(UserSession).where(UserSession.token_hash == token_hash(token))).revoked_at = utcnow()
    client.cookies.clear()
    client.cookies.set(COOKIE_NAME, token)
    assert client.get(CONTROL).status_code == 401
    login(client, "wang")
    assert client.put("/api/admin/roles", json={"user_id": 1, "roles": ["uploader"], "enabled": True}).status_code == 409


def test_preview_atomic_revisions_and_limited_normal_view(client):
    initial = client.get(CONTROL).json()
    assert initial["revision"] == 0 and len(initial["flags"]) == 68
    assert {flag["package"] for flag in initial["flags"]} == set(range(1, 15))
    assert all(flag["enabled"] and flag["blocked_by"] is None for flag in initial["flags"] if flag["key"] != "catalog.remix")
    assert next(flag for flag in initial["flags"] if flag["key"] == "catalog.remix")["enabled"] is False
    changes = {"review.edit": False, "auth.business_login": False}
    preview = client.post(CONTROL + "/preview", json={"revision": 0, "changes": changes})
    assert preview.status_code == 200, preview.text
    shown = {row["key"]: row for row in preview.json()}
    assert shown["review.bulk_edit"]["blocked_by"] == "review.edit"
    assert shown["review.bulk_edit"]["enabled"] is True
    assert save(client, {**changes, "unknown": True}).status_code == 422
    assert save(client, {"review.edit": "false"}).status_code == 422
    successful = save(client, changes)
    assert successful.status_code == 200, successful.text
    assert successful.json()["revision"] == 1
    assert save(client, {"review.edit": True}).json()["code"] == "feature_settings_changed"
    assert save(client, changes, 1).json()["revision"] == 1
    assert client.get("/api/features").json() == {
        "catalog.remix": "catalog.remix",
        "review.edit": "review.edit", "review.bulk_edit": "review.edit", "auth.business_login": "auth.business_login",
    }
    assert login(client, "yang").json()["code"] == "feature_disabled"
    assert login(client, "wang").json()["can_manage_features"]
    with client.app.state.database.session() as session:
        audit = list(session.scalars(select(Oplog).where(Oplog.object_id == KEY)))
        assert len(audit) == 1 and audit[0].user_id == 1
        assert audit[0].after == {"revision": 1, "flags": changes, "reason": "隔离验收"}


def test_inflight_upload_and_independent_search(client):
    login(client, "yang")
    started = create(client)
    yang_cookies = dict(client.cookies)
    assert chunk(client, started, 0, b"abcd").status_code == 200
    login(client, "wang")
    assert save(client, {"upload.new_project": False, "search.semantic": False}).status_code == 200
    client.cookies.clear()
    client.cookies.update(yang_cookies)
    assert client.post("/api/batches", json=body(folder="P002_企业_项目")).json()["code"] == "feature_disabled"
    assert chunk(client, started, 1, b"efgh").status_code == 200
    assert chunk(client, started, 2, b"ij").status_code == 200
    assert finish(client, started).json()["status"] == "已暂存"
    assert client.post("/api/search", json={"mode": "semantic", "query": "茶具"}).json()["code"] == "feature_disabled"
    assert client.post("/api/search", json={"mode": "quick", "query": "茶具"}).status_code == 200
    assert client.get(CONTROL).status_code == 403


def test_v118_upgrade_requires_owner_opt_in_for_remix(settings, tmp_path):
    from contextlib import closing
    from alembic import command
    from alembic.config import Config
    from app.db.database import BACKEND_DIR, Database

    with closing(Database(settings.paths.data_dir)) as old:
        config = Config(str(BACKEND_DIR / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
        with old.engine.begin() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            config.attributes["connection"] = connection
            command.upgrade(config, "0028_action_receipts")
        with old.session() as session:
            session.add(Setting(key=KEY, value={"revision": 3, "flags": {"search.semantic": False}}, encrypted=False))

    settings.paths.dev_nas_dir = tmp_path / "nas"
    settings.feature_control = FeatureControlConfig(user_id=1, username="wang")
    settings.bootstrap_admin = "wang"
    settings.dev_users = [DevUser(username=name, password="dev-password", permissions={"formal": "read"}) for name in ("wang", "yang")]
    with TestClient(create_app(settings, log_dir=tmp_path / "logs")) as client:
        assert login(client, "wang").json()["can_manage_features"]
        assert client.get(CONTROL).json()["revision"] == 3
        assert not login(client, "yang").json()["can_manage_features"]
        assert save(client, {"catalog.remix": True}, 3).status_code == 403
        assert client.get("/api/features").json() == {"search.semantic": "search.semantic", "catalog.remix": "catalog.remix"}
        for path in ["products/1/images", "files/1/products", "sessions/1", "sessions/1/result", "sessions/1/export"]:
            denied = client.get("/api/remix/" + path)
            assert denied.status_code == 403 and denied.json()["detail"]["feature"] == "catalog.remix"
        assert client.post("/api/remix/sessions", json={"request_id": "demo", "product_id": 1, "file_id": 1}).status_code == 403
        assert login(client, "wang").json()["can_manage_features"]
        assert save(client, {"catalog.remix": True}, 3).json()["revision"] == 4
        assert client.get("/api/features").json() == {"search.semantic": "search.semantic"}
        assert save(client, {"catalog.remix": False}, 4).json()["revision"] == 5
        assert client.get("/api/features").json()["catalog.remix"] == "catalog.remix"


def test_damaged_value_requires_explicit_recovery(client):
    with client.app.state.database.session() as session:
        session.add(Setting(key=KEY, value={"revision": 2, "flags": {"search.quick": "no"}}, encrypted=False))
    assert client.get(CONTROL).json()["revision"] == -1
    assert client.get("/api/features").json()["search.quick"] == "search.quick"
    restored = save(client, {"auth.business_login": True, "workbench.business_access": True, "search.quick": True}, -1)
    assert restored.status_code == 200
    assert client.get("/api/features").json()["search.semantic"] == "search.semantic"


def test_reopening_publication_backup_enqueues_pending_publication_once(client):
    system = client.app.state.system
    system.auth.config.recovery.backup_on_publication = True
    with system.auth.database.session() as session:
        active = Job(kind="backup", status="running", payload={"slot": None})
        session.add(active)
        session.flush()
        active_id = active.id
        system.schedule_after_publication(session)

    changes = {"ops.backup_on_publication": False}
    preview = client.post(CONTROL + "/preview", json={"revision": 0, "changes": changes})
    assert preview.status_code == 200, preview.text
    assert preview.json()[0]["backup"]["publication_pending"]
    assert save(client, changes).status_code == 200
    with system.auth.database.session() as session:
        active = session.get(Job, active_id)
        active.status = "done"
        system.backup_job_changed(session, active)
        assert session.scalar(select(Setting).where(Setting.key == PUBLICATION_BACKUP_PENDING))

    changes = {"ops.backup_on_publication": True}
    assert save(client, changes, 1).status_code == 200
    assert save(client, changes, 2).json()["revision"] == 2
    with system.auth.database.session() as session:
        pending, = session.scalars(select(Job).where(Job.kind == "backup", Job.id != active_id)).all()
        assert pending.status == "queued" and pending.payload["source"] == "publication"
        assert session.scalar(select(Setting).where(Setting.key == PUBLICATION_BACKUP_PENDING)) is None


def test_backup_pause_scope_schedule_and_retry_origin(client):
    with client.app.state.database.session() as session:
        previous = Job(kind="backup", status="done", payload={"slot": "2026-11-29 03:00"})
        failed = Job(kind="backup", status="failed", payload={"slot": "2026-11-30 03:00"})
        manual = Job(kind="backup", status="done", payload={"slot": None})
        session.add_all([previous, failed, manual])
        session.flush()
        failed_id = failed.id
        session.add(BackupRecord(job_id=previous.id, name="wb-backup-20261129-0300.zip",
                                 verified_at=datetime(2026, 11, 28, 19)))
    changes = {"ops.backup_schedule": False, "ops.backup_download": False}
    preview = client.post(CONTROL + "/preview", json={"revision": 0, "changes": changes})
    assert preview.status_code == 200, preview.text
    rows = {row["key"]: row["backup"] for row in preview.json()}
    scheduled = rows["ops.backup_schedule"]
    assert scheduled["completed"] == 1 and scheduled["waiting"] == 0
    assert scheduled["last_success_at"].startswith("2026-11-28T19:00:00")
    assert rows["ops.backup_download"]["verified_downloads"] == 1
    assert save(client, changes).status_code == 200
    schedule = client.get("/api/admin/backups/schedule").json()
    assert schedule["paused"]
    assert schedule["last_success_at"] == scheduled["last_success_at"]
    next_slot = datetime.fromisoformat(schedule["next_scheduled_at"])
    assert next_slot > datetime.now(CST) and next_slot.strftime("%H:%M") == client.app.state.system.parameters.backup_time

    errors = client.get("/api/admin/maintenance/errors").json()
    failed_row, = [row for row in errors if row["job_id"] == failed_id]
    assert failed_row["retry_features"] == ["ops.backup_schedule"]
    denied = client.post(f"/api/admin/jobs/{failed_id}/retry")
    assert denied.status_code == 403 and denied.json()["code"] == "feature_disabled"
    login(client, "yang")
    assert client.get("/api/admin/backups/schedule").status_code == 403


def test_paused_queue_filters_before_limit_and_preserves_attempts(database, settings):
    pool = create_session_pool(settings)
    features = FeatureFlags(settings)
    queue = JobQueue(database, pool, features=features)
    observed = []

    def apply(context):
        with database.session() as session:
            features.checkpoint(session, "embedding.required")
        observed.append(context.job.kind)

    for kind in ("thumb", "inspection", "backup", "remix_prompt"):
        queue.register(kind, lambda ctx: observed.append(ctx.job.id))
    queue.register("asset_recovery_apply", apply, exclusive=True)
    flags = {"thumbnail.batch_generate": False, "embedding.required": False, "ops.backup_schedule": False}
    with database.session() as session:
        setting = Setting(key=KEY, value={"revision": 1, "flags": flags}, encrypted=False)
        session.add(setting)
        for _ in range(40):
            queue.enqueue("thumb", {}, session=session)
        scheduled = queue.enqueue("backup", {"slot": "2026-11-30 22:00"}, session=session)
        remix = queue.enqueue("remix_prompt", {}, session=session)
        manual = queue.enqueue("backup", {"slot": None}, session=session)
        task = queue.enqueue("asset_recovery_apply", {"action": "apply"}, session=session)
        inspection = queue.enqueue("inspection", {"slot": None}, session=session)
    assert queue.run_once() and observed == [manual.id]
    assert queue.run_once()
    assert queue.run_once() and observed == [manual.id, inspection.id]
    assert not queue.run_once()
    with database.session() as session:
        assert session.get(Job, scheduled.id).attempts == 0
        assert session.get(Job, remix.id).attempts == 0
        waiting = session.get(Job, task.id)
        assert waiting.status == "queued" and waiting.attempts == 0
        assert waiting.payload["waiting_feature"] == "embedding.required"
        session.get(Setting, setting.id).value = {"revision": 2, "flags": {**flags, "embedding.required": True}}
    assert queue.run_once() and observed[-1] == "asset_recovery_apply"
    queue.shutdown()
    pool.shutdown()


def test_review_publish_vectors_and_cached_media_remain_guarded(settings, tmp_path, monkeypatch):
    from app.db.models import Batch, CatalogFile, Product
    from test_ingest import app_for, progress
    from test_two_stage_review import ALL, CATALOG, Flow

    settings.feature_control = FeatureControlConfig(user_id=4, username="admin")
    app = app_for(settings, tmp_path)
    with TestClient(app) as test:
        flow = Flow(test)
        initial = flow.call("first", "GET", flow.base).json()
        assert flow.call("admin", "PUT", "/api/admin/company-map", CATALOG).status_code == 200

        def change(revision, flags):
            response = flow.call("admin", "PATCH", CONTROL, {"revision": revision, "changes": flags, "reason": "隔离验收"})
            assert response.status_code == 200, response.text

        change(0, {"audit.first": False, "ingest.publish": False, "embedding.required": False})
        assert flow.audit("first", "claim").json()["code"] == "feature_disabled"
        blocked = flow.call("first", "GET", flow.base).json()
        assert not blocked["can_claim"] and blocked["pauses"]["review"]
        change(1, {"audit.first": True})
        assert flow.audit("first", "claim").status_code == 200
        assert flow.audit("first", "pass", ALL).status_code == 200
        assert flow.audit("final", "claim").status_code == 200
        assert flow.audit("final", "pass", ALL).json()["detail"]["feature"] == "ingest.publish"
        viewed = flow.call("final", "GET", flow.base).json()
        assert viewed["review"]["batch"]["review_snapshot_hash"] == initial["review"]["batch"]["review_snapshot_hash"]
        assert viewed["claimed_by_me"] and viewed["pauses"]["pass"]
        change(2, {"ingest.publish": True})
        assert flow.audit("final", "pass", ALL).status_code == 200
        for _ in range(80):
            report = progress(flow)
            if report["error"]:
                break
            test.app.state.jobs._stop.wait(0.025)
        assert report["status"] == "入库中" and "必要向量" in report["error"]
        change(3, {"embedding.required": True})
        assert app.state.jobs.wait_idle(8)
        assert progress(flow)["status"] == "已入库"

        with app.state.database.session() as session:
            asset = session.scalar(select(CatalogFile).where(CatalogFile.project_id == session.get(Batch, flow.bid).project_id))
            product_id = session.scalar(select(Product.id).where(Product.file_id == asset.id))
        download = f"/api/files/{asset.id}/download"
        preview = f"/api/files/{asset.id}/preview"
        change(4, {"ops.thumbnail_rebuild": False})
        with monkeypatch.context() as patch:
            media = app.state.catalog.media
            patch.setattr(media, "_official_thumb", lambda *_: None)
            assert flow.call("other", "GET", preview).status_code == 200
            thumb = flow.call("other", "GET", f"/api/thumbs/{product_id}/300")
            assert thumb.headers["X-Asset-Thumbnail"] == "paused"
            assert not media.thumbnail_directory(asset.id, asset.fingerprint).exists()
        link = flow.call("other", "GET", f"/api/projects/{asset.project_id}").json()["link_id"]
        change(5, {"catalog.download": False, "catalog.preview": False, "catalog.permanent_links": False})
        assert flow.call("other", "HEAD", download).status_code == 403
        headers = {"Cookie": f"{COOKIE_NAME}={flow.cookies['other']}", "Range": "bytes=0-2"}
        assert test.get(download, headers=headers).status_code == 403
        assert flow.call("other", "GET", preview).json()["code"] == "feature_disabled"
        for prefix in ("/l/", "/api/l/"):
            assert flow.call("other", "GET", prefix + link).json()["code"] == "feature_disabled"
        change(6, {"catalog.permanent_links": True})
        assert flow.call("other", "GET", "/api/l/" + link).status_code == 200
        assert flow.call("other", "GET", download).status_code == 403
        check = f"/api/files/{asset.id}/check"
        assert flow.call("other", "GET", check + "?purpose=preview").status_code == 403
        change(7, {"catalog.preview": True})
        preview_check = flow.call("other", "GET", check + "?purpose=preview")
        assert preview_check.status_code == 200 and preview_check.json()["is_image"]
        assert preview_check.json()["url"].startswith(preview + "?")
        assert flow.call("other", "GET", preview_check.json()["url"]).status_code == 200
        assert flow.call("other", "GET", check).status_code == 403


def test_purge_rechecks_after_file_and_requires_final_reviewers_confirmation(settings, tmp_path, monkeypatch):
    from datetime import timedelta

    from app.db.models import CatalogFile, ExpectedDeletion, PostopPlan, Product
    from app.services.postops.executor import PostopExecutor
    from test_ingest import app_for
    from test_postop_execution import approve, create as create_operation, initialized, state, submit

    settings.feature_control = FeatureControlConfig(user_id=4, username="admin")
    app = app_for(settings, tmp_path)
    with TestClient(app) as test:
        flow, project, product, _ = initialized(test, ["单品/杯.jpg", "01定稿文件/保留.ai"])
        params = {"product_ids": [product.id], "reason": "删除检查点验收"}
        void = create_operation(flow, project, "void", params)
        submit(flow, void, params)
        approve(flow)
        assert app.state.jobs.wait_idle(8)
        with app.state.database.session() as session:
            eligible_at = utcnow() - timedelta(days=settings.purge.cooling_days + 1)
            for row in (session.get(Product, product.id), session.get(CatalogFile, product.file_id)):
                row.voided_at = eligible_at
            completed = session.get(PostopPlan, void)
            completed.progress = {**completed.progress, "published_at": eligible_at.isoformat()}
        params["confirm"] = product.product_code
        purge = create_operation(flow, project, "purge", params, "admin")
        submit(flow, purge, params, "admin")
        proposed = flow.call("admin", "POST", CONTROL + "/preview", {
            "revision": 0, "changes": {"postop.purge": False},
        })
        assert proposed.status_code == 200, proposed.text
        frozen_scope, = proposed.json()[0]["deletions"]
        assert frozen_scope["completed_files"] == 0 and frozen_scope["remaining_files"] == 2
        approve(flow)
        path = f"/api/operations/{purge}/execute"
        args = {"confirm_code": product.product_code}
        delete_one = PostopExecutor._delete_one

        def pause_after_one(executor, context, fs, plan, record, row):
            delete_one(executor, context, fs, plan, record, row)
            if record.completed_at:
                return
            with executor.auth.database.session() as session:
                actor = session.get(User, flow.users["admin"])
                executor.auth.features.save(session, actor, 0, {"postop.purge": False}, "检查点验收", "测试")

        with monkeypatch.context() as patch:
            patch.setattr(PostopExecutor, "_delete_one", pause_after_one)
            assert flow.call("final", "POST", path, args).status_code == 200
            assert app.state.jobs.wait_idle(8)
        assert not state(flow, purge)["can_resume"]
        assert flow.call("final", "POST", path, args).json()["code"] == "feature_disabled"
        with app.state.database.session() as session:
            records = list(session.scalars(select(ExpectedDeletion).where(ExpectedDeletion.batch_id == purge)))
            assert len(records) == 2 and sum(row.completed_at is not None for row in records) == 1
            assert session.scalar(select(Job).where(Job.status == "paused")).attempts == 0
        proposed = flow.call("admin", "POST", CONTROL + "/preview", {
            "revision": 1, "changes": {"postop.purge": True},
        })
        assert proposed.status_code == 200, proposed.text
        running_scope, = proposed.json()[0]["deletions"]
        assert running_scope["completed_files"] == 1 and running_scope["remaining_files"] == 1
        reopened = flow.call("admin", "PATCH", CONTROL, {
            "revision": 1, "changes": {"postop.purge": True}, "reason": "允许终审再次确认",
        })
        assert reopened.status_code == 200
        assert state(flow, purge)["can_resume"]
        assert flow.call("admin", "POST", path, args).status_code == 403
        assert flow.call("final", "POST", path, {}).status_code == 422
        assert flow.call("final", "POST", path, args).status_code == 200
        assert app.state.jobs.wait_idle(8)
        assert state(flow, purge)["status"] == "已入库"


def test_running_ai_batch_can_finish_children_while_new_runs_wait(database, settings):
    pool = create_session_pool(settings)
    queue = JobQueue(database, pool, features=FeatureFlags(settings))
    runs = []
    queue.register("ai_tag_batch", lambda context: runs.append(context.job.payload["run_id"]))
    queue.register("ai_tag_product", lambda context: runs.append(context.job.payload["run_id"]))
    admitted = queue.enqueue("ai_tag_batch", {"batch_id": 6, "run_id": "admitted"})
    assert queue.run_once() and runs == ["admitted"]
    with database.session() as session:
        assert session.get(Job, admitted.id).status == "done"
        session.add(Setting(key=KEY, value={"revision": 1, "flags": {"ai.batch_tag": False}}, encrypted=False))
    child = queue.enqueue("ai_tag_product", {"batch_id": 6, "run_id": "admitted", "product_id": 2})
    blocked_batch = queue.enqueue("ai_tag_batch", {"batch_id": 8, "run_id": "future"})
    single = queue.enqueue("ai_tag_product", {"batch_id": 6, "run_id": "admitted", "single": "retry"})
    assert queue.run_once() and runs == ["admitted", "admitted"]
    assert not queue.run_once()
    with database.session() as session:
        assert session.get(Job, child.id).status == "done"
        assert session.get(Job, blocked_batch.id).attempts == session.get(Job, single.id).attempts == 0
    queue.shutdown()
    pool.shutdown()


def test_business_switch_describes_affected_actions_and_restores_individual_settings(client):
    toggle = {"workbench.business_access": False, "search.quick": False}
    preview = client.post(CONTROL + "/preview", json={"changes": toggle, "revision": 0})
    changes = {row["key"]: row for row in preview.json()}
    for key in ("nas.browse", "search.semantic", "catalog.download", "review.edit",
                "audit.first", "upload.new_project", "ai.retry", "postop.retag", "ops.usage_dashboard"):
        assert changes[key]["enabled"] and changes[key]["blocked_by"] == "workbench.business_access"
    assert "ops.backup_manual" not in changes and "thumbnail.batch_generate" not in changes
    assert save(client, toggle).status_code == 200
    flags = {row["key"]: row for row in client.get(CONTROL).json()["flags"]}
    assert flags["review.submit"]["blocked_by"] == "workbench.business_access"
    assert save(client, {"workbench.business_access": True}, 1).status_code == 200
    flags = {row["key"]: row for row in client.get(CONTROL).json()["flags"]}
    assert flags["review.submit"]["blocked_by"] is None and flags["search.quick"]["blocked_by"] == "search.quick"
