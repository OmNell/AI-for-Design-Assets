"""巡检异常必须能沿双审流程闭环，保留原件证据和备份门禁。"""
from hashlib import sha256

import pytest
from sqlalchemy import select

from app.db.models import Batch, CatalogFile, HistoryVersion, InspectionFinding, Oplog, Project, ReviewSnapshot
from app.services import archive
from app.services.maintenance.settings import backup_allowed
from app.services.nas import Region
from app.services.nas.factory import create_paths
from app.services.postops import drift
from app.services.postops.manifest import purge_preview
from test_maintenance import inspect, maintained
from test_postop_drafts import upload
from test_postop_execution import approve, state
from test_two_stage_review import ALL


RELATIVE = "01定稿文件/漂移.ai"
NEW = b"Externally overwritten design"


def _root(settings, project):
    return settings.paths.dev_nas_dir / create_paths(settings).join(Region.FORMAL, project.current_path)


def _scan(app, settings):
    fs = app.state.auth.pool.system()
    return app.state.recovery_admin._scan(fs, create_paths(settings).root(Region.FORMAL))


def test_initial_version_relocation_can_be_repaired_and_verified(maintained):
    flow, project, settings, _ = maintained
    app = flow.client.app
    assert project.asset_version == 0
    folder = _root(settings, project)
    old_archive = (folder / archive.PROJECT_FILE).read_bytes()
    renamed = "01定稿文件/新位置.ai"
    (folder / RELATIVE).rename(folder / renamed)
    _, findings = inspect(flow)
    assert {row["kind"] for row in findings} == {"moved", "archive_broken"}
    assert next(row for row in findings if row["kind"] == "moved")["auto_fixed"]
    assert (folder / archive.PROJECT_FILE).read_bytes() == old_archive
    assert _scan(app, settings)[1]["unresolved"] == 1
    prod = settings.model_copy(update={"mode": "prod"})
    with app.state.database.session() as db:
        assert not backup_allowed(db, prod)
    repairs = flow.call("admin", "GET", "/api/archive/repairs").json()
    assert repairs[0]["project_id"] == project.id and repairs[0]["ready"]
    response = flow.call("admin", "POST", f"/api/projects/{project.id}/archive/repair")
    assert response.status_code == 201
    bid = response.json()["batch_id"]
    assert flow.call("admin", "POST", f"/api/batches/{bid}/operation/submit", {"params": {}}).status_code == 200
    flow.base = f"/api/review/{bid}"
    approve(flow, first="admin")
    assert app.state.jobs.wait_idle(8)
    assert state(flow, bid)["status"] == "已入库"
    fs = app.state.auth.pool.system()
    restored = archive.parse(fs, create_paths(settings).join(Region.FORMAL, project.current_path))
    assert next(row for row in restored["files"] if row["rel_path"] == RELATIVE)["physical_rel_path"] == renamed
    assert _scan(app, settings)[0]["items"][0]["kind"] == "same"
    with app.state.database.session() as db:
        assert backup_allowed(db, prod)
    assert inspect(flow)[1] == []


def _replace(flow, project, data):
    base = upload(flow, project.id, {RELATIVE: data})
    file, = flow.call("one", "GET", base + "/operation").json()["conflicts"]
    body = {"params": {"files": [{"id": file["id"], "choice": "replace"}]}}
    assert flow.call("one", "PUT", base + "/operation", body).status_code == 200
    assert flow.call("one", "POST", base + "/confirm").json()["status"] == "待核对"
    return base, file


@pytest.mark.parametrize("scan", [True, False])
def test_drift_requires_matching_upload_and_inspection_before_submission(maintained, scan):
    flow, project, settings, _ = maintained
    (_root(settings, project) / RELATIVE).write_bytes(NEW)
    if scan:
        inspect(flow)
    base, file = _replace(flow, project, b"Not the observed file" if scan else NEW)
    assert file["external_change"] == scan
    response = flow.call("one", "POST", base + "/submit", {})
    assert response.status_code == 409 and response.json()["code"] == "formal_drift_unverified"
    with flow.client.app.state.database.session() as db:
        assert db.get(Batch, int(base.split("/")[-1])).status == "待核对"


def test_drift_replacement_requires_both_reviews_and_keeps_evidence(maintained):
    flow, project, settings, _ = maintained
    app = flow.client.app
    path = _root(settings, project) / RELATIVE
    original = sha256(path.read_bytes()).hexdigest()
    path.write_bytes(NEW)
    found, = inspect(flow)[1]
    base, file = _replace(flow, project, NEW)
    bid = int(base.split("/")[-1])
    assert file["external_change"]
    assert flow.call("one", "POST", base + "/submit", {}).status_code == 200
    flow.base = f"/api/review/{bid}"
    proof, = flow.call("first", "GET", flow.base).json()["operation"]["external_replacements"]
    assert proof["finding_id"] == found["id"] and proof["original"] == original
    assert proof["fingerprint"] == sha256(NEW).hexdigest()
    assert flow.audit("first", "claim").status_code == 200
    assert flow.audit("first", "pass", ALL).status_code == 200
    assert flow.audit("final", "claim").status_code == 200
    path.write_bytes(b"Second overwrite")
    response = flow.audit("final", "pass", ALL)
    assert response.status_code == 409 and response.json()["code"] == "formal_drift_changed"
    with app.state.database.session() as db:
        assert db.get(CatalogFile, found["file_id"]).fingerprint == original
        assert db.get(InspectionFinding, found["id"]).resolved_at is None
    path.write_bytes(NEW)
    assert flow.audit("final", "pass", ALL).status_code == 200
    assert app.state.jobs.wait_idle(8)
    assert state(flow, bid)["status"] == "已入库"
    with app.state.database.session() as db:
        assert not db.get(Batch, bid).lock_active
        assert db.get(InspectionFinding, found["id"]).resolved_at
        old = db.get(CatalogFile, found["file_id"])
        assert old.fingerprint == original and old.status == "replaced"
        history = db.scalar(select(HistoryVersion).where(HistoryVersion.file_id == old.id))
        assert history.expected_missing and history.reason == drift.EXTERNAL and history.old_fingerprint == original
        assert db.scalar(select(Oplog.id).where(Oplog.action == "双审确认外部覆盖文件"))
        snapshot = db.scalar(select(ReviewSnapshot).where(ReviewSnapshot.batch_id == bid))
        assert snapshot.content["operation"]["external_replacements"] == [proof]
        current = db.get(Project, project.id)
        assert (_root(settings, current) / RELATIVE).read_bytes() == path.read_bytes() == NEW
        active = db.scalar(select(CatalogFile).where(CatalogFile.rel_path == RELATIVE, CatalogFile.status == "active"))
        assert active.id != old.id and active.fingerprint == proof["fingerprint"]
        preview = purge_preview(db, current, {"project": True, "reason": "仅预览"}, immediate=True)
        assert len([row for row in preview["files"] if row["file_id"] == active.id]) == 2
        assert not any(row["file_id"] == old.id for row in preview["files"])
    assert flow.call("one", "GET", f"/api/files/{old.id}/download").json()["code"] == "file_overwritten"
    assert _scan(app, settings)[0]["items"][0]["kind"] == "same"
    assert inspect(flow)[1] == []


def test_backup_schedule_matches_write_gate_in_readonly_mode(maintained):
    flow, *_ = maintained
    service = flow.client.app.state.system
    service.auth.config.recovery.read_only = True
    status = flow.call("admin", "GET", "/api/admin/backups/schedule").json()
    assert status["paused"] and "只读" in status["write_blocked_reason"] and status["next_scheduled_at"]
    assert service.trigger("backup") is None
    assert flow.call("admin", "POST", "/api/admin/maintenance/backup/run").json()["code"] == "backup_unconfirmed"


def test_external_main_replacement_keeps_visual_confirmation_and_product_link(maintained):
    from app.db.models import Link, Product
    from test_ai_pipeline import describe_all
    from test_postop_drafts import image_bytes
    from test_review import confirm_fields

    flow, project, settings, _ = maintained
    app = flow.client.app
    relative = "单品/杯.jpg"
    changed = image_bytes("red")
    (_root(settings, project) / relative).write_bytes(changed)
    with app.state.database.session() as db:
        old = db.scalar(select(Product).where(Product.project_id == project.id))
        old_link = db.scalar(select(Link.link_id).where(Link.kind == "product", Link.target_id == old.id))
    inspect(flow)
    base = upload(flow, project.id, {relative: changed})
    conflict, = flow.call("one", "GET", base + "/operation").json()["conflicts"]
    assert conflict["external_change"]
    params = {"files": [{"id": conflict["id"], "choice": "replace"}]}
    assert flow.call("one", "PUT", base + "/operation", {"params": params}).status_code == 200
    assert flow.call("one", "POST", base + "/confirm").json()["code"] == "pre_descriptions_required"
    describe_all(flow.client, base)
    assert flow.call("one", "POST", base + "/confirm").status_code == 200
    assert app.state.jobs.wait_idle(8)
    product, = flow.call("one", "GET", base + "/products").json()["products"]
    assert product["visual_ai_succeeded"]
    params["products"] = [{"id": product["id"], "existing_product_id": old.id}]
    assert flow.call("one", "PUT", base + "/operation", {"params": params}).status_code == 200
    detail = flow.call("one", "GET", base + "/products").json()
    assert detail["pending"]["fields_unconfirmed"] == 11
    confirm_fields(flow.client, base, detail["products"][0])
    assert flow.call("one", "POST", base + "/submit", {}).status_code == 200
    bid = int(base.split("/")[-1])
    flow.base = f"/api/review/{bid}"
    approve(flow)
    assert app.state.jobs.wait_idle(8)
    assert state(flow, bid)["status"] == "已入库"
    with app.state.database.session() as db:
        current = db.get(Product, old.id)
        assert current.product_code == old.product_code and current.file_id != old.file_id
        assert db.scalar(select(Link.link_id).where(Link.kind == "product", Link.target_id == current.id)) == old_link
    assert _scan(app, settings)[0]["items"][0]["kind"] == "same"
    assert inspect(flow)[1] == []
