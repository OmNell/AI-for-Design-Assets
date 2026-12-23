"""增量响应、授权、SHA-256、限流、回退兼容性。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Batch, Setting, User
from app.main import create_app
from app.services.upload.resources import MIB, UploadPolicy
from test_upload import body, chunk, create, file_path, finish, headers, prefix, upload_client
from test_postop_drafts import formal, upload


def test_compact_complete_no_snapshot_legacy_replay_and_acl(upload_client, monkeypatch):
    client = upload_client
    request = body(size=4)
    request["files"].append({"rel_path":"01定稿文件/目录/文档.pdf","size":4})
    batch = create(client, request)
    svc = client.app.state.upload
    base = f"/api/batches/{batch['id']}"
    normal = svc._snapshot
    def deny(*args, **kwargs):
        raise AssertionError("增量回执不应查询完整批次")
    monkeypatch.setattr(svc, "_snapshot", deny)
    for i, file in enumerate(batch["files"]):
        route = f"{base}/files/{file['id']}"
        assert client.put(route + "/chunks/0", content=b"abcd", headers=headers(batch)).status_code == 200
        reply = client.post(route + "/complete?compact=true", headers=headers(batch))
        assert reply.status_code == 200, reply.text
        value = reply.json()
        assert set(value) == {"batch_id", "batch_status", "file"}
        assert value["file"]["id"] == file["id"]
        assert value["batch_status"] == ("上传中" if i == 0 else "已暂存")
        assert value["file"]["fingerprint"] == hashlib.sha256(b"abcd").hexdigest()
        assert value["file"]["fingerprint_kind"] == "full"
        assert client.post(route + "/complete?compact=true", headers=headers(batch)).status_code == 200
    monkeypatch.setattr(svc, "_snapshot", normal)
    assert len(finish(client, batch).json()["files"]) == 2
    assert not svc._hashes and not svc._active
    with svc.database.session() as session:
        assert "fingerprint_kinds" not in session.get(Batch, batch["id"]).payload
    status = base + "/thumbnail-status"
    states = client.get(status).json()["files"]
    assert len(states) == 1 and states[0]["id"] == batch["files"][0]["id"]
    other = TestClient(client.app)
    assert other.post("/api/auth/login", json={"username":"two", "password":"fake"}).status_code == 200
    assert other.get(status).status_code == 403
    assert other.get("/api/admin/upload-resources").status_code == 403


def test_same_length_replacement_invalidates_incremental_digest(upload_client):
    client = upload_client
    batch = create(client, body(size=8))
    assert chunk(client, batch, 0, b"abcd").is_success
    path = file_path(client, batch)
    replacement = path.with_suffix(".part")
    replacement.write_bytes(b"evil")
    replacement.replace(path)
    assert chunk(client, batch, 1, b"efgh").is_success
    assert finish(client, batch).json()["code"] == "fingerprint_unverified"
    base = f"/api/batches/{batch['id']}"
    assert client.post(base + "/pause", headers=headers(batch)).is_success
    assert not client.app.state.upload._hashes
    resumed = client.post(base + "/resume", json={**body(size=8), **prefix(b"abcdefgh")})
    assert resumed.json()["differences"]["changed"] == ["单品/图片.JPG"]


def test_conflicting_retry_does_not_skip_bytes_or_double_hash(upload_client, monkeypatch):
    client = upload_client
    batch = create(client, body(size=4))
    assert chunk(client, batch, 0, b"abcd").is_success
    assert chunk(client, batch, 0, b"evil").json()["code"] == "chunk_content_mismatch"
    assert chunk(client, batch, 0, b"abcd").is_success
    import app.services.upload.service as service
    monkeypatch.setattr(service, "fingerprint", lambda *a: 1/0)
    assert finish(client,batch).json()["files"][0]["fingerprint"] == hashlib.sha256(b"abcd").hexdigest()


def test_resume_trims_orphan_tail_and_preserves_proof(upload_client):
    client = upload_client
    batch = create(client, body(size=8))
    assert chunk(client, batch, 0, b"abcd").is_success
    base = f"/api/batches/{batch['id']}"
    assert client.post(base + "/pause", headers=headers(batch)).is_success
    path = file_path(client, batch)
    path.write_bytes(b"abcdtail")
    resumed = client.post(base + "/resume", json={**body(size=8), **prefix(b"abcd")}).json()
    assert path.read_bytes() == b"abcd"
    path.write_bytes(b"1234")
    assert chunk(client, resumed, 1, b"efgh").is_success
    assert finish(client, resumed).json()["code"] == "fingerprint_unverified"


def test_shorter_prefix_requires_review_before_replacing(upload_client):
    client = upload_client
    batch = create(client, body(size=8))
    assert chunk(client, batch, 0, b"abcd").is_success
    path = file_path(client, batch)
    path.write_bytes(b"ab")
    assert chunk(client, batch, 1, b"efgh").json()["code"] == "file_size_mismatch"
    assert path.read_bytes() == b"ab"
    base = f"/api/batches/{batch['id']}"
    assert client.post(base + "/pause", headers=headers(batch)).is_success
    response = client.post(base + "/resume", json={**body(size=8), **prefix(b"abcd")})
    assert response.json()["differences"]["changed"] == ["单品/图片.JPG"]


def test_final_transaction_rollback_does_not_release_turn(upload_client, monkeypatch):
    from sqlalchemy import event
    client = upload_client
    batch = create(client, body(size=4))
    assert chunk(client, batch, 0, b"abcd").is_success
    svc = client.app.state.upload
    original = svc._completion

    def fail(_):
        raise RuntimeError("模拟最后一次提交失败")

    def arrange_failure(session, *args):
        event.listen(session, "before_commit", fail, once=True)
        return original(session, *args)

    with monkeypatch.context() as patch:
        patch.setattr(svc, "_completion", arrange_failure)
        with pytest.raises(RuntimeError, match="模拟最后一次提交失败"):
            finish(client, batch)
    assert svc.compute.owns(batch["id"])
    assert svc._active[batch["id"]].remaining == 1
    assert finish(client, batch).json()["status"] == "已暂存"
    assert not svc.compute.owns(batch["id"])


def test_supplement_catalog_loaded_once_and_released(formal, monkeypatch):
    import app.services.upload.service as service
    flow, project = formal
    original = service.catalog_files
    calls = []
    def observed(session, project_id):
        calls.append(project_id)
        return original(session, project_id)
    monkeypatch.setattr(service, "catalog_files", observed)
    upload(flow, project, {"01定稿文件/旧稿.ai":b"new", "01定稿文件/新稿.ai":b"extra"})
    assert calls == [project]
    assert not flow.client.app.state.upload._catalogs


def test_pause_during_throttle_is_prompt_and_does_not_write(upload_client):
    client = upload_client
    svc = client.app.state.upload
    svc.chunk_bytes = 4*MIB
    svc.budget.configure(UploadPolicy(limit_mib=1))
    batch = create(client, body(size=4*MIB))
    transfer = svc._active[batch["id"]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(chunk, client, batch, 0, bytes(4*MIB))
        deadline = time.monotonic() + 3
        while not transfer.heartbeat and time.monotonic() < deadline:
            time.sleep(.01)
        assert transfer.heartbeat
        pause = pool.submit(client.post, f"/api/batches/{batch['id']}/pause", headers=headers(batch))
        assert pause.result(timeout=2).json()["status"] == "上传中断"
        assert pending.result(timeout=1).status_code == 409
    assert not file_path(client, batch).exists() and not transfer.reading


def test_admin_new_batches_only_and_legacy_parameter_roundtrip(upload_client, tmp_path):
    client = upload_client
    state = client.app.state
    with state.database.session() as session:
        session.scalar(select(User).where(User.username == "one")).roles = ["uploader","admin"]
    original = create(client)
    url = "/api/settings/system"
    value = client.get(url).json()
    policy = dict(value["upload_policy"], mode="eco", limit_mib=10, adaptive=True)
    value.update(chunk_mb=16, parallel_files=1, upload_policy=policy)
    assert client.put(url, json=value).is_success
    legacy = dict(value)
    legacy.pop("upload_policy")
    assert client.put(url, json=legacy).json()["upload_policy"] == policy
    assert client.put(url, json={**value, "upload_policy": {**policy, "high": 96}}).status_code == 422
    assert chunk(client, original, 0, b"abcd").is_success
    another = create(client, body("P2026-企业-测试"))
    assert another["queued"] and another["parallel_files"] == 1 and another["chunk_bytes"] == 16*MIB
    stats = client.get("/api/admin/upload-resources").json()
    assert stats["waiting_uploads"] == 1 and stats["received"] == 4 and stats["files"] == 1
    assert stats["chunk_bytes"] == 4 and stats["limit_mib"] == 10
    assert stats["scope"] in ("system", "container")
    with state.database.session() as session:
        old = session.scalar(select(Setting).where(Setting.key == "system_runtime"))
        assert "upload_policy" not in old.value
    for batch in [original, another]:
        assert client.post(f"/api/batches/{batch['id']}/pause", headers=headers(batch)).is_success
    with TestClient(create_app(state.settings, log_dir=tmp_path / "log2")) as restarted:
        assert restarted.app.state.upload.budget.policy.model_dump() == policy
