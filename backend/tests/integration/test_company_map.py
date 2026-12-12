"""全员协作维护企业对照表，沿用上传、审核和管理端的同一份目录。"""
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from app.db.models import Oplog
from test_feature_flags import client, login, save
from test_two_stage_review import CATALOG, flow


MAP = "/api/company-map"
LEGACY = "/api/admin/company-map"
EDIT = "ops.company_map_edit"
BUSINESS = "workbench.business_access"


def test_member_can_create_move_rename_and_remove_with_audit(flow):
    initial = flow.call("other", "GET", MAP)
    assert "no-store" in initial.headers["cache-control"]
    revision = initial.json()["revision"]
    created = flow.call("other", "PUT", MAP, {**CATALOG, "revision": revision})
    assert created.status_code == 200, created.text
    snapshot = created.json()
    assert snapshot == flow.call("admin", "GET", LEGACY).json()
    industry, company = snapshot["industries"][0], snapshot["companies"][0]
    assert company["industry_id"] == industry["id"]
    assert flow.call("one", "GET", flow.batch).json()["recommended_path"].endswith("01酒业/01酒企")
    with flow.client.app.state.database.session() as session:
        log = session.scalar(select(Oplog).where(Oplog.object_type == "company_map"))
        assert log.user_id == flow.users["other"] and log.role == "uploader"
        assert log.before["revision"] == revision and log.after["revision"] == snapshot["revision"]

    flow.roles("other", [])
    moved = flow.call("other", "PUT", MAP, {
        "revision": snapshot["revision"], "industries": [{"name": "食品"}],
        "companies": [{"id": company["id"], "name": "酒厂", "aliases": ["企业", "酒企"], "industry_name": "食品"}],
        "deleted_industry_ids": [industry["id"]],
    }).json()
    assert moved["companies"][0]["industry_id"] == moved["industries"][0]["id"]
    assert flow.call("one", "GET", flow.batch).json()["recommended_path"].endswith("02食品/01酒厂")
    tree = flow.call("first", "GET", "/api/catalog/tree").json()[0]["industries"]
    assert len(tree) == 1 and tree[0]["companies"][0]["aliases"] == ["企业", "酒企"]
    removed = flow.call("other", "PUT", MAP, {
        "revision": moved["revision"], "deleted_company_ids": [company["id"]],
        "deleted_industry_ids": [moved["industries"][0]["id"]],
    })
    assert removed.status_code == 200
    assert not removed.json()["industries"] and not removed.json()["companies"]
    assert flow.call("one", "GET", flow.batch).json()["recommended_path"] is None


def test_invalid_child_rolls_back_whole_tree_and_concurrent_edits_cannot_overwrite(flow):
    initial = flow.call("other", "GET", MAP).json()
    for member in ("admin", "other"):
        assert flow.call(member, "PUT", MAP, CATALOG).json()["code"] == "company_map_changed"
    duplicate = {"name": "另一家", "industry_name": "酒业", "aliases": ["企业"]}
    invalid = {**CATALOG, "revision": initial["revision"], "companies": [*CATALOG["companies"], duplicate]}
    assert flow.call("other", "PUT", MAP, invalid).json()["code"] == "duplicate_name"
    assert flow.call("first", "GET", MAP).json() == initial

    def add_industry(member):
        return flow.call(member, "PUT", MAP, {"revision": initial["revision"], "industries": [{"name": member}]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        winner, stale = sorted(pool.map(add_industry, ("other", "first")), key=lambda r: r.status_code)
    assert winner.status_code == 200 and winner.json()["industries"][0]["seq"] == 1
    assert stale.status_code == 409 and stale.json()["code"] == "company_map_changed"
    assert flow.call("admin", "GET", MAP).json() == winner.json()


def test_login_required_and_admin_routes_remain_restricted(flow):
    for method in ("GET", "PUT"):
        assert flow.client.request(method, MAP, json=CATALOG, headers={"Cookie": ""}).status_code == 401
        assert flow.call("other", method, LEGACY, CATALOG).status_code == 403
    disable = {"user_id": flow.users["other"], "enabled": False, "roles": ["uploader"]}
    assert flow.call("admin", "PUT", "/api/admin/roles", disable).status_code == 200
    assert flow.call("other", "GET", MAP).status_code == 401
    assert flow.call("other", "PUT", MAP, CATALOG).status_code == 401


def test_edit_pause_keeps_tree_visible_and_business_pause_blocks_access(client):
    assert save(client, {EDIT: False}).status_code == 200
    assert login(client, "yang").status_code == 200
    assert client.get("/api/features").json()[EDIT] == EDIT
    body = {**CATALOG, "revision": client.get(MAP).json()["revision"]}
    assert client.get("/api/catalog/tree").status_code == 200
    paused = client.put(MAP, json=body)
    assert paused.status_code == 403 and paused.json()["detail"]["feature"] == EDIT
    login(client, "wang")
    assert client.put(LEGACY, json=body).status_code == 403
    flags = save(client, {EDIT: True, BUSINESS: False}, revision=1).json()["flags"]
    assert next(flag for flag in flags if flag["key"] == EDIT)["blocked_by"] == BUSINESS
    assert login(client, "yang").status_code == 200
    for response in (client.get(MAP), client.put(MAP, json=body)):
        assert response.status_code == 403 and response.json()["detail"]["feature"] == BUSINESS


def test_recovery_read_only_is_visible_to_members_and_enforced_for_everyone(client):
    client.app.state.auth.config.recovery.read_only = True
    assert client.put(LEGACY, json=CATALOG).json()["code"] == "recovery_read_only"
    assert login(client, "yang").status_code == 200
    assert client.get("/api/features").json()[EDIT] == "recovery_read_only"
    before = client.get(MAP).json()
    result = client.put(MAP, json={**CATALOG, "revision": before["revision"]})
    assert result.status_code == 403 and result.json()["code"] == "recovery_read_only"
    assert client.get(MAP).json() == before
