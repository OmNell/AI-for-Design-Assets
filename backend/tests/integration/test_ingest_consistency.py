"""入库前的可恢复性、审核图补建及商品证据链回归，仅使用临时 NAS 和模拟 AI。"""
import hashlib
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.db.models import Batch, BatchFile, Job, Oplog, Product, ReviewRound, ReviewSnapshot, Setting, User
from app.services.ai.client import FakeAiClient
from app.services.features import KEY
from app.services.jobs import JobFailure
from app.services.nas import Region
from app.services.nas.factory import create_paths
from app.services.thumbs.images import cached_variant, VARIANT_SIZES
import app.services.thumbs as thumbnails
from test_ai_pipeline import client, describe_all, login
from test_ingest import app_for, progress, start
from test_postop_drafts import image_bytes, upload
from test_postop_execution import initialized, approve, state
from test_review import confirm_fields, ready
import test_two_stage_review as stages
from test_two_stage_review import ALL, CATALOG, Flow


def test_preflight_blocks_marker_and_required_file_before_upload(client):
    blocked = ["_工作台入库校验", "_工作台入库校验.TMP", "_工作台版本标记", "04授权文件", "01定稿文件", "中间过程文件"]
    paths = [*blocked, "单品/杯.jpg", "02设计方案/04授权文件"]
    body = {"folder_name": "P001_企业_项目", "files": [{"rel_path": path, "size": 1} for path in paths]}
    result = client.post("/api/batches/precheck", json=body)
    assert [i["path"] for i in result.json()["issues"] if i["level"] == "block"] == blocked
    response = client.post("/api/batches", json={**body, "won": True, "acks": ["P08"]})
    assert response.status_code == 422 and response.json()["code"] == "preflight_blocked"
    with client.app.state.database.session() as session:
        assert session.scalar(select(Batch.id)) is None


def final_review(flow, catalog=CATALOG):
    mapping = flow.call("admin", "PUT", "/api/admin/company-map", catalog)
    assert mapping.status_code == 200, mapping.text
    assert flow.audit("first", "claim").status_code == 200
    assert flow.audit("first", "pass", ALL).status_code == 200
    assert flow.audit("final", "claim").status_code == 200
    return mapping.json()["companies"]


def test_final_destination_too_long_stays_editable_and_can_be_shortened(settings, tmp_path):
    with TestClient(app_for(settings, tmp_path)) as c:
        path = "02设计方案/" + "x" * 126 + ".ai"
        flow = Flow(c, ["单品/杯.jpg", path])
        companies = final_review(flow, {
            "industries": [{"name": "商品及礼品设计行业"}, {"name": "酒业"}],
            "companies": [{"name": "南方地区销售总部", "industry_name": "商品及礼品设计行业", "aliases": ["企业"]},
                          {"name": "酒企", "industry_name": "酒业"}]})
        result = flow.audit("final", "pass", ALL)
        assert result.status_code == 422 and result.json()["code"] == "operation_path_too_long", result.text
        assert result.json()["detail"]["rel_path"] == path
        with c.app.state.database.session() as session:
            assert session.get(Batch, flow.bid).status == "待终审"
            assert session.scalar(select(Job.id).where(Job.kind == "ingest")) is None
            assert session.scalar(select(ReviewRound.id).where(ReviewRound.stage == "final", ReviewRound.decision == "pass")) is None
        short = next(row for row in companies if row["name"] == "酒企")
        result = flow.audit("final", "path", {"won": True, "company_id": short["id"]})
        assert result.status_code == 200, result.text
        assert flow.audit("final", "pass", ALL).status_code == 200
        assert c.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"


@pytest.mark.parametrize("occupied", ["p001_另一个企业_重复编号", "p001-另一个企业-重复编号"])
def test_occupied_target_can_still_be_rejected(settings, tmp_path, occupied):
    with TestClient(app_for(settings, tmp_path)) as c:
        flow = Flow(c)
        final_review(flow)
        location = flow.call("final", "GET", flow.base).json()["path"]["effective"]
        root = settings.paths.dev_nas_dir / create_paths(settings).join(Region.FORMAL, location)
        root.parent.mkdir(parents=True, exist_ok=True)
        root.write_bytes(b"test")
        assert flow.audit("final", "pass", ALL).json()["code"] == "ingest_destination_conflict"
        root.unlink()
        (root / occupied).mkdir(parents=True)
        assert flow.audit("final", "pass", ALL).json()["code"] == "ingest_destination_conflict"
        assert flow.audit("final", "reject", {"comment": "请核对重复编号"}).status_code == 200


def test_retained_directory_is_frozen_and_legacy_snapshot_still_requires_exact_files(settings, tmp_path, monkeypatch):
    def append_remove(c, base, product):
        confirm_fields(c, base, product)
        url = base + "/products"
        response = c.post(url, data={"kind": "set"}, files={"file": ("新套装.jpg", image_bytes("green"), "image/jpeg")})
        assert response.status_code == 200 and c.app.state.jobs.wait_idle(8)
        pid = next(row["id"] for row in response.json()["products"] if row["kind"] == "set")
        assert c.delete(url + f"/{pid}").status_code == 200

    monkeypatch.setattr(stages, "confirm_fields", append_remove)
    with TestClient(app_for(settings, tmp_path)) as c:
        flow = Flow(c)
        with c.app.state.database.session() as session:
            batch = session.get(Batch, flow.bid)
            frozen = session.scalar(select(ReviewSnapshot).where(ReviewSnapshot.batch_id == batch.id)).content
            assert "套装" in frozen["directories"] and [row["rel_path"] for row in frozen["files"]] == ["单品/杯.jpg"]
            legacy = SimpleNamespace(batch=batch, snapshot=SimpleNamespace(content={**frozen, "directories": []}))
            root = create_paths(settings).join(Region.TEMP, batch.batch_no, batch.payload["folder_name"])
        fs = next(iter(c.app.state.auth.pool._sessions.values()))
        c.app.state.ingest._verify_files(fs, legacy, root, after_rename=False)
        extra = settings.paths.dev_nas_dir / root / "套装" / "未知.jpg"
        extra.write_bytes(b"other")
        with pytest.raises(JobFailure, match="清单"):
            c.app.state.ingest._verify_files(fs, legacy, root, after_rename=False)
        extra.unlink()
        start(flow)
        assert c.app.state.jobs.wait_idle(8) and progress(flow)["status"] == "已入库"


def test_thumbnail_rebuild_requires_authorization_fingerprint_and_feature(settings, tmp_path):
    with TestClient(app_for(settings, tmp_path)) as c:
        flow = Flow(c)
        assert flow.audit("first", "claim").status_code == 200
        file_id = flow.product["batch_file_id"]
        directory = settings.paths.data_dir / "thumbs" / "batch" / str(flow.bid) / str(file_id)
        url = flow.batch + f"/thumbs/{file_id}/1600"
        (directory / "1600.jpg").unlink()
        (directory / "1024.jpg").unlink()
        assert flow.call("other", "GET", url).status_code == 403
        with c.app.state.database.session() as session:
            session.add(Setting(key=KEY, value={"revision": 1, "flags": {"thumbnail.batch_generate": False}}, encrypted=False))
        assert flow.call("first", "GET", url).status_code == 403
        assert not (directory / "1600.jpg").exists()
        with c.app.state.database.session() as session:
            session.delete(session.scalar(select(Setting).where(Setting.key == KEY)))
        response = flow.call("first", "GET", url)
        assert response.status_code == 200 and response.content == cached_variant(directory, 1600)
        assert all(cached_variant(directory, size) for size in VARIANT_SIZES)
        (directory / "1600.jpg").write_bytes(b"corrupt")
        assert flow.call("first", "GET", url).status_code == 200
        assert cached_variant(directory, 1600)
        with c.app.state.database.session() as session:
            file = session.get(BatchFile, file_id)
            batch = session.get(Batch, flow.bid)
            path = create_paths(settings).join(Region.TEMP, batch.batch_no, batch.payload["folder_name"], file.rel_path)
            assert session.scalar(select(Oplog.user_id).where(Oplog.action == "补建批次缩略图")) == flow.users["first"]
        (settings.paths.dev_nas_dir / path).write_bytes(image_bytes("red"))
        (directory / "1600.jpg").unlink()
        response = flow.call("first", "GET", url)
        assert response.status_code == 404 and response.json()["detail"]["retryable"] is False
        assert "指纹" in response.json()["detail"]["reason"] and not (directory / "1600.jpg").exists()


def test_thumbnail_permission_revoked_during_rebuild(settings, tmp_path, monkeypatch):
    with TestClient(app_for(settings, tmp_path)) as c:
        flow = Flow(c)
        file_id = flow.product["batch_file_id"]
        path = settings.paths.data_dir / "thumbs" / "batch" / str(flow.bid) / str(file_id) / "300.jpg"
        path.unlink()
        original = thumbnails.render_variants

        def revoke_after_render(*args):
            original(*args)
            with c.app.state.database.session() as session:
                session.get(User, flow.users["first"]).roles = ["uploader"]

        monkeypatch.setattr(thumbnails, "render_variants", revoke_after_render)
        assert flow.call("first", "GET", flow.batch + f"/thumbs/{file_id}/300").status_code == 403
        assert not path.exists()


def test_each_ai_recommendation_remains_distinct_from_manual_value(client):
    base = ready(client, ["单品/杯.jpg", "套装/茶具.jpg", "单品/调用失败.jpg"])
    products = client.get(base + "/products").json()["products"]
    item = next(row for row in products if row["display_name"] == "杯")
    url = base + f"/products/{item['id']}"
    assert client.patch(url, json={"tags": {"material": "手工指定"}}).status_code == 200
    assert client.post(url + "/retry-ai").status_code == 200 and client.app.state.jobs.wait_idle(8)
    with client.app.state.database.session() as session:
        records = list(session.scalars(select(Oplog).where(Oplog.action == "记录 AI 商品识别建议").order_by(Oplog.id)))
        suggestions = [entry.after for entry in records if entry.after["batch_product_id"] == item["id"]]
        assert [entry["single"] for entry in suggestions] == [False, True]
        assert len({entry["job_id"] for entry in suggestions}) == 2
        assert all(entry["tags"]["material"] == item["tags"]["material"]["ai_value"] != "手工指定" and
                   "ai_raw_result" not in entry and len(entry["fingerprint"]) == 64 for entry in suggestions)
        group = next(entry.after for entry in records if entry.after["kind"] == "set")
        assert group["relation_items"] and group["ai_model"] and group["run_id"]
        failure = session.scalar(select(Oplog).where(Oplog.action == "AI 商品处理结束", Oplog.result == "失败"))
        assert failure.after["error"] and failure.after["job_id"] and failure.after["batch_product_id"]
    login(client, "admin")
    params = {"object_type": "batch", "object_id": base.rsplit("/", 1)[-1], "action": "记录 AI 商品识别建议"}
    page = client.get("/api/admin/oplog", params=params).json()
    assert page["total"] == 3
    assert {row["after"]["job_id"] for row in page["items"]} == {entry.after["job_id"] for entry in records}


def test_recommendation_log_redacts_model_text_and_private_fields(client, monkeypatch):
    secret = "example-private-credential"
    text = "内容只用于测试，不应出现在日志中"
    encrypted = client.app.state.cipher.encrypt(secret)
    with client.app.state.database.session() as session:
        session.add(Setting(key="ai", value={"api_key_enc": encrypted}, encrypted=True))

    def generate(*args, **kwargs):
        return json.dumps({"tags": {"category": "玻璃水杯", "material": "企业 /private/dept/a",
                            "color": secret, "usage_scene": kwargs["pre_description"], "size": "大" * 256,
                            "craft": "Bearer some-test-key"}, "free_text": text})

    monkeypatch.setattr(FakeAiClient, "generate", generate)
    base = ready(client, ["单品/杯.jpg"])
    login(client, "admin")
    params = {"object_type": "batch", "object_id": base.rsplit("/", 1)[-1], "action": "记录 AI 商品识别建议"}
    page = client.get("/api/admin/oplog", params=params).json()
    exported = client.get("/api/admin/oplog/export", params=params).text
    assert page["total"] == 1 and "记录 AI 商品识别建议" in exported
    values = page["items"][0]["after"]
    assert values["tags"]["category"] == "玻璃水杯"
    assert values["free_text_sha256"] == hashlib.sha256(text.encode()).hexdigest() and values["free_text_length"] == len(text)
    assert "free_text" not in values and max(map(len, values["tags"].values())) <= 128
    for sensitive in [secret, encrypted, "企业", "/private", "这是一只水杯", "some-test-key", text]:
        assert sensitive not in json.dumps(page, ensure_ascii=False) and sensitive not in exported


def test_supplement_records_existing_items_separately(settings, tmp_path):
    with TestClient(app_for(settings, tmp_path)) as c:
        flow, project, first, _ = initialized(c)
        base = upload(flow, project.id, {"套装/全家福.jpg": image_bytes("green")})
        describe_all(c, base)
        assert flow.call("one", "POST", base + "/confirm").status_code == 200
        assert c.app.state.jobs.wait_idle(8)
        with c.app.state.database.session() as session:
            log = session.scalar(select(Oplog).where(Oplog.object_type == "batch", Oplog.object_id == base.rsplit("/", 1)[-1],
                                                       Oplog.action == "记录 AI 商品识别建议"))
            assert log.after["existing_item_ids"] == [first.id] and log.after["relation_items"] == []


@pytest.mark.parametrize("replacement", [False, True])
def test_product_numbers_logged_once_for_first_ingest_and_supplement(settings, tmp_path, replacement):
    with TestClient(app_for(settings, tmp_path)) as c:
        flow, project, first, _ = initialized(c)
        base = upload(flow, project.id, {"单品/追加.jpg": image_bytes("red")})
        describe_all(c, base)
        assert flow.call("one", "POST", base + "/confirm").status_code == 200
        assert c.app.state.jobs.wait_idle(8)
        product = flow.call("one", "GET", base + "/products").json()["products"][0]
        params = {"products": [{"id": product["id"], "existing_product_id": first.id if replacement else None}]}
        assigned = flow.call("one", "PUT", base + "/operation", {"params": params})
        assert assigned.status_code == 200, assigned.text
        product = flow.call("one", "GET", base + "/products").json()["products"][0]
        confirm_fields(c, base, product)
        submitted = flow.call("one", "POST", base + "/submit", {})
        assert submitted.status_code == 200, submitted.text
        batch_id = int(base.rsplit("/", 1)[-1])
        flow.base = f"/api/review/{batch_id}"
        approve(flow)
        assert c.app.state.jobs.wait_idle(8)
        assert state(flow, batch_id)["status"] == "已入库"
        with c.app.state.database.session() as session:
            logs = list(session.scalars(select(Oplog).where(Oplog.action.in_(["分配商品编号", "补充商品编号映射"])).order_by(Oplog.id)))
            assert [log.object_id for log in logs] == [str(flow.bid), str(batch_id)]
            assert logs[0].after["products"][0]["product_id"] == first.id
            for log, expected in zip(logs, [flow.product, product], strict=True):
                mapping = log.after["products"][0]
                assert mapping["batch_product_id"] == expected["id"]
                assert mapping["batch_file_id"] == expected["batch_file_id"]
                assert mapping["product_code"] == session.get(Product, mapping["product_id"]).product_code
            assert logs[1].after["products"][0]["reused"] is replacement
