"""四类项目应共用上传、送审、归档和检索路径。"""
import pytest
from fastapi.testclient import TestClient

from app.db.models import Batch, Project
from app.services import archive
from app.services.nas import Region
from app.services.nas.factory import create_paths
from test_ingest import app_for, progress, start
from test_two_stage_review import ALL, CATALOG, Flow


@pytest.mark.parametrize(("category", "folder", "label"), [
    (True, "01已中标项目", "已中标"),
    (False, "02未中标项目", "未中标"),
    ("paused", "03暂停项目", "暂停项目"),
    ("self_developed", "04自研项目", "自研项目"),
])
def test_category_round_trip(settings, tmp_path, category, folder, label):
    app = app_for(settings, tmp_path)
    with TestClient(app) as client:
        flow = Flow(client, ["单品/水杯.jpg", "中间过程文件/草案.psd"], won=category)
        start(flow)
        assert app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        with app.state.database.session() as session:
            batch = session.get(Batch, flow.bid)
            project = session.get(Project, batch.project_id)
            assert batch.won == project.won == category
            assert project.current_path.startswith(folder + "/")
            manifest = archive.from_catalog(session, project)
            archive.validate(manifest)
            assert manifest["project"]["won"] == category
            root = settings.paths.dev_nas_dir / create_paths(settings).root(Region.FORMAL) / project.current_path
            assert (root / "中间过程文件/草案.psd").is_file()
            content = archive.documents(manifest)[archive.PROJECT_FILE]
            assert (root / archive.PROJECT_FILE).read_text(encoding="utf-8-sig") == content
        for key in ("true", "false", "paused", "self_developed"):
            page = flow.call("one", "GET", f"/api/projects?won={key}").json()
            assert page["total"] == int(str(category).lower() == key)
        result = flow.call("one", "POST", "/api/search", {"mode": "quick", "query": label}).json()
        assert [row["won"] for row in result["projects"]] == [category]
        hit = flow.call("one", "POST", "/api/search", {"mode": "quick", "query": "水杯", "won": category}).json()
        assert [row["won"] for row in hit["products"]] == [category]


def test_final_reviewer_can_redirect_new_category(settings, tmp_path):
    app = app_for(settings, tmp_path)
    with TestClient(app) as client:
        flow = Flow(client, won="paused")
        company = flow.call("admin", "PUT", "/api/admin/company-map", CATALOG).json()["companies"][0]
        assert flow.audit("first", "claim").status_code == 200
        assert flow.audit("first", "pass", ALL).status_code == 200
        assert flow.audit("final", "claim").status_code == 200
        change = flow.audit("final", "path", {"company_id": company["id"], "won": "self_developed"})
        assert change.json()["path"]["effective"].startswith("04自研项目/")
        assert flow.audit("final", "pass", ALL).status_code == 200
        assert app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"
        with app.state.database.session() as session:
            batch = session.get(Batch, flow.bid)
            assert session.get(Project, batch.project_id).won == "self_developed"
            assert batch.won == "paused"
