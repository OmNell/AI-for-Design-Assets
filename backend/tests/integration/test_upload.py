from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import timedelta
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.config import DevUser, Settings, PathsConfig
from app.db.models import Batch, BatchFile, CompanyIndustryMap, Oplog, PreflightAck, Project, UserSession, utcnow
from app.main import create_app
from app.services.auth.service import COOKIE_NAME, UPLOAD_DEVICE_COOKIE

from test_ai_pipeline import describe_all


@pytest.fixture
def upload_client(settings: Settings, tmp_path: Path) -> Iterator[TestClient]:
    settings.paths.dev_nas_dir = tmp_path / "nas"
    settings.dev_users = [DevUser(username=name, password="fake", permissions={"temp": "write", "formal": "read"}) for name in ("one", "two")]
    with TestClient(create_app(settings, log_dir=tmp_path / "logs")) as client:
        assert client.post("/api/auth/login", json={"username": "one", "password": "fake"}).status_code == 200
        # 测试配置保持生产结构，仅缩小服务的内存分片数值以覆盖多次顺序写。
        client.app.state.upload.chunk_bytes = 4
        yield client


def body(folder: str = "P001-企业-项目", name: str = "单品/图片.JPG", size: int = 10) -> dict[str, object]:
    return {"folder_name": folder, "won": True, "acks": ["P07", "P08", "P09"], "files": [
        {"rel_path": "单品", "is_dir": True}, {"rel_path": "04授权文件", "is_dir": True},
        {"rel_path": "05 详情页/空文件夹", "is_dir": True},
        {"rel_path": "Thumbs.db", "size": 200, "mtime": 1},
        {"rel_path": name, "size": size, "mtime": 1000},
    ]}


def prefix(data: bytes) -> dict:
    return {"prefixes": {"单品/图片.JPG": {"length": len(data), "sha256": hashlib.sha256(data).hexdigest()}}}


def create(client: TestClient, payload: dict[str, object] | None = None) -> dict:
    response = client.post("/api/batches", json=payload or body())
    assert response.status_code == 200, response.text
    return response.json()


def headers(batch: dict) -> dict[str, str]:
    return {"X-Upload-Token": batch["upload_token"], "Content-Type": "application/octet-stream"}


def file_path(client: TestClient, batch: dict, relative: str = "单品/图片.JPG") -> Path:
    return client.app.state.settings.paths.dev_nas_dir / "工作台临时区" / batch["batch_no"] / batch["folder_name"] / relative


def chunk(client: TestClient, batch: dict, index: int, data: bytes):
    return client.put(f'/api/batches/{batch["id"]}/files/{batch["files"][0]["id"]}/chunks/{index}', content=data, headers=headers(batch))


def finish(client: TestClient, batch: dict):
    return client.post(f'/api/batches/{batch["id"]}/files/{batch["files"][0]["id"]}/complete', headers=headers(batch))


def test_upload_duplicate_out_of_order_complete_confirm(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client)
    assert len(batch["files"]) == 1
    assert file_path(client, batch, "05 详情页/空文件夹").is_dir()
    assert chunk(client, batch, 1, b"efgh").status_code == 409
    assert chunk(client, batch, 0, b"abcd").json()["bytes_received"] == 4
    assert chunk(client, batch, 0, b"abcd").json()["bytes_received"] == 4
    assert chunk(client, batch, 0, b"xxxx").status_code == 409
    assert finish(client, batch).status_code == 409
    assert chunk(client, batch, 1, b"efgh").status_code == 200
    assert chunk(client, batch, 2, b"ij").status_code == 200
    done = finish(client, batch)
    assert done.status_code == 200 and done.json()["status"] == "已暂存"
    assert finish(client, batch).json()["status"] == "已暂存"
    day = client.get("/api/usage/dashboard").json()["days"][-1]
    assert (day["new_files"], day["files"], day["bytes"]) == (1, 1, 10)
    assert file_path(client, batch).read_bytes() == b"abcdefghij"
    assert done.json()["files"][0]["fingerprint"] == hashlib.sha256(b"abcdefghij").hexdigest()
    describe_all(client, f'/api/batches/{batch["id"]}')
    assert client.post(f'/api/batches/{batch["id"]}/confirm').json()["status"] == "AI 处理中"
    assert client.post(f'/api/batches/{batch["id"]}/confirm').status_code == 409
    canceled = client.post(f'/api/batches/{batch["id"]}/cancel', json={"reason": "重复素材"})
    assert canceled.status_code == 200 and canceled.json()["status"] == "已终止"
    assert canceled.json()["termination_reason"] == "重复素材"
    assert file_path(client, batch).read_bytes() == b"abcdefghij"
    with client.app.state.database.session() as session:
        assert "P08" in list(session.scalars(select(PreflightAck.rule_code)))
        assert session.scalar(select(Project)) is None


def test_precheck_acks_existing_code_and_tampered_path(upload_client: TestClient) -> None:
    client = upload_client
    invalid = body(folder="不是三段")
    assert any(issue["rule_code"] == "P01" for issue in client.post('/api/batches/precheck', json=invalid).json()["issues"])
    with client.app.state.database.session() as session:
        entry = session.scalar(select(Oplog).where(Oplog.action == "上传预检"))
        assert entry.result == "拦截" and "P01" in entry.after["rules"]["block"]
    assert client.post('/api/batches', json=invalid).status_code == 422
    payload = body(); payload["acks"] = []
    assert client.post('/api/batches', json=payload).status_code == 422
    assert client.post('/api/batches', json=body(name="../escape")).status_code == 422
    assert client.post('/api/batches', json=body(name="单品/child/pic.png")).status_code == 422
    assert client.post('/api/batches', json=body(name="套装档案/file.png")).status_code == 422
    with client.app.state.database.session() as session:
        session.add(Project(project_code="P001", company_name="企业", project_name="项目", won=True, folder_name="P001_企业_项目"))
    result = client.post('/api/batches/precheck', json=body()).json()
    assert result["code_status"] == "exists" and result["project_id"] > 0
    assert result["issues"][0]["rule_code"] == "P02"
    assert result["issues"][0]["message"] == "该项目已入库，请从项目页发起补充"
    assert client.post('/api/batches', json=body()).status_code == 422


def test_root_separator_preserves_full_code_company_and_inner_names(upload_client: TestClient) -> None:
    client = upload_client
    with client.app.state.database.session() as session:
        session.add(Project(project_code="P2026", company_name="其他", project_name="旧项目",
                            won=True, folder_name="P2026_其他_旧项目"))
        company = CompanyIndustryMap(company_name="青禾食品", aliases=["青禾"], company_seq=1,
                                     industry_name="食品", industry_seq=1)
        session.add(company)
    folder = "P2026-0012-青禾-中秋礼盒-二期"
    image = "单品/杯子_蓝色-正面.jpg"
    payload = body(folder, name=image, size=4)
    preview = client.post("/api/batches/precheck", json=payload).json()
    assert (preview["code_status"], preview["project_code"], preview["company_name"], preview["project_name"]) == (
        "new", "P2026-0012", "青禾", "中秋礼盒-二期")
    assert preview["company_id"] == company.id
    batch = create(client, payload)
    assert batch["folder_name"] == batch["original_folder_name"] == folder
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    assert file_path(client, batch, image).read_bytes() == b"abcd"
    assert client.post("/api/batches", json=body("P2026-0012_另一家_其他项目")).json()["code"] == "project_busy"


def test_legacy_supplement_keeps_formal_folder_even_with_hyphens(upload_client: TestClient) -> None:
    client = upload_client
    legacy = "P2026-0012_企业-分部_春季-礼盒"
    path = f"01已中标项目/01食品/01企业/{legacy}"
    (client.app.state.settings.paths.dev_nas_dir / "设计资产" / path).mkdir(parents=True)
    with client.app.state.database.session() as session:
        project = Project(project_code="P2026-0012", company_name="企业", project_name="春季-礼盒",
                          won=True, folder_name=legacy, current_path=path)
        session.add(project)
    incoming = "P2026-0012-企业-补充"
    response = client.post(f"/api/projects/{project.id}/ops/supplement", json=body(incoming))
    assert response.status_code == 200, response.text
    assert response.json()["folder_name"] == legacy
    assert response.json()["original_folder_name"] == incoming


def test_ambiguous_legacy_conversion_is_blocked_before_upload(upload_client: TestClient) -> None:
    payload = body("P2026-0012_企业-分部_春季礼盒")
    issues = upload_client.post("/api/batches/precheck", json=payload).json()["issues"]
    assert any(issue["rule_code"] == "P01" and issue["level"] == "block" for issue in issues)
    assert upload_client.post("/api/batches", json=payload).json()["code"] == "preflight_blocked"


def test_paused_legacy_batch_keeps_original_directory_and_bytes(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client, body("P2026-0012-企业-礼盒", size=8))
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    base = f'/api/batches/{batch["id"]}'
    assert client.post(base + "/pause", headers=headers(batch)).status_code == 200
    # 模拟升级前的临时目录和批次记录，企业段中还有一个短横线。
    legacy = "P2026-0012_企业-分部_礼盒"
    root = file_path(client, batch).parent.parent
    root.rename(root.with_name(legacy))
    with client.app.state.database.session() as session:
        stored = session.get(Batch, batch["id"])
        stored.payload = {**stored.payload, "folder_name": legacy, "original_folder_name": legacy}
        stored.temp_path = f"{stored.batch_no}/{legacy}"
    response = client.post(base + "/resume", json={**body(legacy, size=8), **prefix(b"abcd")})
    assert response.status_code == 200, response.text
    resumed = response.json()
    assert resumed["folder_name"] == legacy and resumed["files"][0]["bytes_received"] == 4
    assert chunk(client, resumed, 1, b"efgh").status_code == 200
    assert not root.exists() and file_path(client, resumed).read_bytes() == b"abcdefgh"


def test_queue_h_code_cancel(upload_client: TestClient) -> None:
    client = upload_client
    first = create(client, {**body("H-企业-历史"), "historical_year": 2025})
    second = create(client, {**body("H_企业_历史"), "historical_year": 2025})
    assert first["project_code"] == "H2025-0001" and second["project_code"] == "H2025-0002"
    assert second["queued"] and not first["queued"]
    assert first["folder_name"] == "H2025-0001-企业-历史"
    assert second["folder_name"] == "H2025-0002-企业-历史"
    assert chunk(client, second, 0, b"abcd").status_code == 409
    assert client.post(f'/api/batches/{first["id"]}/cancel', json={"reason": "重复素材"}).json()["status"] == "已终止"
    assert file_path(client, first).parent.parent.is_dir()
    state = client.get(f'/api/batches/{second["id"]}/upload-state', headers=headers(second)).json()
    assert not state["queued"]
    assert client.post(f'/api/batches/{second["id"]}/cancel', json={"reason": "重复素材"}).status_code == 200


@pytest.mark.parametrize("termination", ["expire", "logout"])
def test_active_upload_survives_expiry_but_logout_requires_resume(upload_client: TestClient, termination: str) -> None:
    client = upload_client
    batch = create(client)
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    if termination == "expire":
        with client.app.state.database.session() as session:
            session.execute(update(UserSession).values(expires_at=utcnow() - timedelta(hours=1)))
        expired = client.get('/api/auth/me')
        assert expired.status_code == 401 and "set-cookie" not in expired.headers
        client.cookies.delete(COOKIE_NAME)  # Browser expires its own cookie at Max-Age.
        client.app.state.upload.expire_idle()
        assert client.get('/api/batches').status_code == 401
        assert client.get(f'/api/batches/{batch["id"]}/upload-state', headers=headers(batch)).status_code == 401
        assert chunk(client, batch, 1, b"efgh").status_code == 200
        assert chunk(client, batch, 2, b"ij").status_code == 200
        assert finish(client, batch).json()["status"] == "已暂存"
        assert chunk(client, batch, 0, b"abcd").status_code == 401
        return
    else:
        assert client.post('/api/auth/logout').status_code == 200
    assert chunk(client, batch, 1, b"efgh").status_code == 401
    assert client.get(f'/api/batches/{batch["id"]}/upload-state', headers=headers(batch)).status_code == 401
    assert client.get('/api/batches').status_code == 401
    assert client.get('/api/batches/summary').status_code == 401
    assert client.post('/api/auth/login', json={"username": "one", "password": "fake"}).status_code == 200
    assert client.get(f'/api/batches/{batch["id"]}').json()["status"] == "上传中断"
    resumed = client.post(f'/api/batches/{batch["id"]}/resume', json={**body(), **prefix(b"abcd")}).json()
    assert resumed["files"][0]["bytes_received"] == 4
    assert chunk(client, resumed, 1, b"efgh").status_code == 200


@pytest.mark.parametrize("case", ["unstarted", "wrong_token", "other_device", "logout", "disabled", "idle"])
def test_expired_upload_continuation_is_scoped(upload_client: TestClient, case: str) -> None:
    client = upload_client
    batch = create(client)
    if case != "unstarted":
        assert chunk(client, batch, 0, b"abcd").status_code == 200
    with client.app.state.database.session() as session:
        session.execute(update(UserSession).values(expires_at=utcnow() - timedelta(hours=1)))
        if case == "disabled":
            from app.db.models import User
            session.execute(update(User).values(enabled=False))
    client.cookies.delete(COOKIE_NAME)
    if case == "other_device":
        client.cookies.delete(UPLOAD_DEVICE_COOKIE)
    elif case == "wrong_token":
        batch["upload_token"] = "wrong"
    elif case == "logout":
        assert client.post("/api/auth/logout").status_code == 200
    elif case == "idle":
        upload = client.app.state.upload
        upload._activity[batch["id"]] -= 65
        upload.expire_idle()
    assert chunk(client, batch, 1, b"efgh").status_code in (401, 403)
    if case == "unstarted":
        assert not file_path(client, batch).exists()
    else:
        assert file_path(client, batch).stat().st_size == 4


def test_resume_same_manifest_changed_manifest_and_reset(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client)
    chunk(client, batch, 0, b"abcd")
    assert client.post(f'/api/batches/{batch["id"]}/pause', headers=headers(batch)).status_code == 200
    changed = body(size=11)
    response = client.post(f'/api/batches/{batch["id"]}/resume', json=changed)
    assert response.status_code == 200 and response.json()["differences"]["changed"] == ["单品/图片.JPG"]
    assert file_path(client, batch).read_bytes() == b"abcd"
    accepted = client.post(f'/api/batches/{batch["id"]}/resume', json={**changed, "accept_changes": True}).json()
    assert accepted["files"][0]["bytes_received"] == 0 and accepted["upload_token"]
    assert chunk(client, accepted, 0, b"ABCD").status_code == 200
    assert client.post(f'/api/batches/{batch["id"]}/resume', json={**body(), "folder_name": "X_别家_项目"}).status_code == 422
    assert chunk(client, batch, 0, b"abcd").status_code == 409


def test_file_tail_after_crash_is_rolled_back(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client)
    chunk(client, batch, 0, b"abcd")
    with file_path(client, batch).open('ab') as stream:
        stream.write(b"orphan")
    assert chunk(client, batch, 1, b"efgh").status_code == 200
    assert file_path(client, batch).read_bytes() == b"abcdefgh"


def test_restart_relogin_resume_falls_back_to_stream_hash(upload_client: TestClient, tmp_path: Path) -> None:
    client = upload_client
    batch = create(client)
    chunk(client, batch, 0, b"abcd")
    config = client.app.state.settings
    # 使用同一 SQLite 和 NAS 根的新进程替身，独立池与全新哈希缓存。
    with TestClient(create_app(config, log_dir=tmp_path / "logs2")) as restarted:
        restarted.app.state.upload.chunk_bytes = 4
        assert restarted.post('/api/auth/login', json={"username": "one", "password": "fake"}).status_code == 200
        assert restarted.get('/api/batches').json()[0]["status"] == "上传中断"
        resumed = restarted.post(f'/api/batches/{batch["id"]}/resume', json={**body(), **prefix(b"abcd")}).json()
        assert resumed["files"][0]["bytes_received"] == 4
        assert chunk(restarted, resumed, 1, b"efgh").status_code == 200
        assert chunk(restarted, resumed, 2, b"ij").status_code == 200
        assert finish(restarted, resumed).json()["files"][0]["fingerprint"] == hashlib.sha256(b"abcdefghij").hexdigest()


def test_other_user_tokens_ownership_role_and_wrong_file(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client)
    assert client.get('/api/batches/999').status_code == 404
    assert client.post('/api/batches/999/confirm').status_code == 404
    assert client.post(f'/api/batches/{batch["id"]}/files/999/complete', headers=headers(batch)).status_code == 404
    assert client.get(f'/api/batches/{batch["id"]}/upload-state', headers={"X-Upload-Token": "invalid"}).status_code == 409
    client.post('/api/auth/login', json={"username": "two", "password": "fake"})
    for url in (f'/api/batches/{batch["id"]}', f'/api/batches/{batch["id"]}/upload-state'):
        assert client.get(url).status_code == 403
    assert client.post(f'/api/batches/{batch["id"]}/cancel', json={"reason": "重复素材"}).status_code == 403
    assert client.post(f'/api/batches/{batch["id"]}/resume', json=body()).status_code == 403
    assert client.get('/api/batches').json() == []


def test_empty_files_directories_and_bounded_body(upload_client: TestClient) -> None:
    client = upload_client
    payload = body(name="空文件", size=0)
    payload["files"].append({"rel_path": "单品/主图.jpg", "size": 4})
    batch = create(client, payload)
    empty = finish(client, batch).json()
    assert empty["files"][0]["fingerprint"] == hashlib.sha256(b"").hexdigest()
    assert empty["files"][0]["fingerprint_kind"] == "full"
    image = {**batch, "files": [batch["files"][1]]}
    assert chunk(client, image, 0, b"abcd").status_code == 200
    assert finish(client, image).json()["status"] == "已暂存"
    assert file_path(client, batch, "空文件").stat().st_size == 0
    assert client.post(f'/api/batches/{batch["id"]}/cancel', json={"reason": "重复素材"}).json()["status"] == "已终止"
    # 等上批缩略图退出队列，再测试已获准上传的分片长度限制。
    assert client.app.state.jobs.wait_idle()
    next_batch = create(client)
    assert not next_batch["queued"]
    assert chunk(client, next_batch, 0, b"12345").status_code == 413
    assert chunk(client, next_batch, -1, b"1234").status_code == 422
    assert client.post(f'/api/batches/{next_batch["id"]}/confirm').status_code == 409
    assert client.get('/api/batches/precheck').status_code == 422
    client.cookies.clear()
    assert finish(client, batch).status_code == 401


def test_queue_fifo_and_restart_does_not_leave_unreachable_queue(upload_client: TestClient, tmp_path: Path) -> None:
    client = upload_client
    first, second, third = (create(client, body(f"P{n}_企业_项目")) for n in range(1, 4))
    assert second["queued"] and third["queued"]
    client.post(f'/api/batches/{first["id"]}/pause', headers=headers(first))
    assert client.get(f'/api/batches/{third["id"]}/upload-state', headers=headers(third)).json()["queued"]
    assert not client.get(f'/api/batches/{second["id"]}/upload-state', headers=headers(second)).json()["queued"]
    with TestClient(create_app(client.app.state.settings, log_dir=tmp_path / "restart")) as restarted:
        restarted.post('/api/auth/login', json={"username": "one", "password": "fake"})
        rows = restarted.get('/api/batches').json()
        assert len(rows) == 3
        assert all(row["status"] == "上传中断" and not row["queued"] for row in rows)


def test_resume_joins_tail_and_cannot_bypass_prefix_verification(upload_client: TestClient, monkeypatch) -> None:
    client = upload_client
    old = create(client, body(size=8))
    assert chunk(client, old, 0, b"abcd").status_code == 200
    base = f'/api/batches/{old["id"]}'
    assert client.post(base + "/pause", headers=headers(old)).status_code == 200
    first, second = [create(client, body(f"P{n}_企业_项目")) for n in (2, 3)]
    upload = client.app.state.upload
    original = upload._read_prefix
    reads = []

    def observe(*args):
        reads.append(args[-1])
        return original(*args)

    monkeypatch.setattr(upload, "_read_prefix", observe)
    request = {**body(size=8), **prefix(b"abcd")}
    for _ in range(2):
        waiting = client.post(base + "/resume", json=request).json()
        assert waiting["queued"] and waiting["resume_pending"] and waiting["queue_ahead"] == 2
        assert not waiting["upload_token"] and not reads
    assert client.post(f'/api/batches/{second["id"]}/pause', headers=headers(second)).status_code == 200
    status_url = base + "/upload-state?compact=true"
    state = client.get(status_url).json()
    assert state["queue_ahead"] == 1 and "files" not in state
    upload._activity[first["id"]] -= 65
    upload.expire_idle()
    state = client.get(status_url).json()
    assert state["queue_ahead"] == 0 and state["resume_pending"] and state["queued"]
    assert not reads and chunk(client, old, 1, b"efgh").status_code == 409
    resumed = client.post(base + "/resume", json=request).json()
    assert reads == [4] and not resumed["queued"] and not resumed["resume_pending"]
    assert chunk(client, resumed, 1, b"efgh").status_code == 200
    assert finish(client, resumed).json()["files"][0]["fingerprint"] == hashlib.sha256(b"abcdefgh").hexdigest()


def test_queued_client_disconnect_drops_turn_without_creating_nas_folder(upload_client: TestClient) -> None:
    client = upload_client
    first, idle, next_batch = [create(client, body(f"P{n}_企业_项目")) for n in (1, 2, 3)]
    assert next_batch["queue_ahead"] == 2
    client.app.state.upload._activity[idle["id"]] -= 61
    client.app.state.upload.expire_idle()
    status = client.get(f'/api/batches/{idle["id"]}/upload-state').json()
    assert status["status"] == "上传中断" and not status["queued"]
    assert not file_path(client, idle).parent.parent.exists()
    assert client.post(f'/api/batches/{first["id"]}/pause', headers=headers(first)).status_code == 200
    assert not client.get(f'/api/batches/{next_batch["id"]}/upload-state').json()["queued"]


def test_resume_added_missing_and_done_files_are_preserved(upload_client: TestClient) -> None:
    client = upload_client
    payload = body(size=4)
    payload["files"].append({"rel_path": "01定稿文件/待删除.txt", "size": 4, "mtime": 1})
    batch = create(client, payload)
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    assert finish(client, batch).json()["files"][0]["upload_status"] == "done"
    client.post(f'/api/batches/{batch["id"]}/pause', headers=headers(batch))
    assert client.app.state.jobs.wait_idle()  # 等待已上传主图的缩略图任务完成
    changed = {**body(size=4), **prefix(b"abcd")}
    changed["files"].append({"rel_path": "02设计方案/新增.txt", "size": 1, "mtime": 2})
    preview = client.post(f'/api/batches/{batch["id"]}/resume', json=changed).json()
    assert preview["differences"]["missing"] == ["01定稿文件/待删除.txt"]
    assert preview["differences"]["added"] == ["02设计方案/新增.txt"]
    assert len(client.get(f'/api/batches/{batch["id"]}').json()["files"]) == 2
    resumed = client.post(f'/api/batches/{batch["id"]}/resume', json={**changed, "accept_changes": True}).json()
    assert resumed["files"][0]["upload_status"] == "done" and resumed["files"][0]["bytes_received"] == 4
    assert file_path(client, batch).read_bytes() == b"abcd"
    added = resumed["files"][1]
    assert client.put(f'/api/batches/{batch["id"]}/files/{added["id"]}/chunks/0', content=b"X", headers=headers(resumed)).status_code == 200
    assert client.post(f'/api/batches/{batch["id"]}/files/{added["id"]}/complete', headers=headers(resumed)).json()["status"] == "已暂存"


def test_upload_permission_revocation_rejects_independent_token(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client)
    with client.app.state.database.session() as session:
        from app.db.models import User
        session.get(User, 1).roles = ["admin"]
    assert chunk(client, batch, 0, b"abcd").status_code == 403
    assert client.post('/api/batches/precheck', json=body()).status_code == 403
    assert client.post('/api/batches', json=body()).status_code == 403


def test_second_device_cannot_drive_active_session_of_same_user(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client)
    auth = client.app.state.auth
    original = client.cookies.get("nas_workbench_session")
    assert client.post('/api/auth/login', json={"username": "one", "password": "fake"}).status_code == 200
    assert chunk(client, batch, 0, b"abcd").json()["code"] == "upload_session_mismatch"
    assert client.post(f'/api/batches/{batch["id"]}/resume', json=body()).status_code == 409
    assert client.post('/api/auth/logout').status_code == 200
    assert auth.context(original, "原设备").user.username == "one"
    client.cookies.set("nas_workbench_session", original, domain="testserver.local", path="/")
    assert chunk(client, batch, 0, b"abcd").status_code == 200


def test_first_ingest_requires_main_image_and_historical_year(upload_client: TestClient) -> None:
    client = upload_client
    docs_only = body(name="02设计方案/资料.txt")
    issues = client.post("/api/batches/precheck", json=docs_only).json()["issues"]
    assert any(i["rule_code"] == "P07" and i["level"] == "block" for i in issues)
    assert client.post("/api/batches", json=docs_only).status_code == 422
    assert client.post("/api/batches", json=body(size=0)).status_code == 422
    assert client.post("/api/batches", json=body("H_企业_项目")).json()["code"] == "historical_year_required"


def test_active_ingest_conflict_and_termination_release(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client)
    assert client.post("/api/batches", json=body()).json()["code"] == "project_busy"
    assert client.post(f'/api/batches/{batch["id"]}/cancel', json={"reason": "  "}).status_code == 422
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    assert client.post(f'/api/batches/{batch["id"]}/cancel', json={"reason": " 改用另一套 "}).json()["termination_reason"] == "改用另一套"
    repeated = client.post(f'/api/batches/{batch["id"]}/cancel', json={"reason": "另一原因"}).json()
    assert repeated["termination_reason"] == "改用另一套"
    assert file_path(client, batch).read_bytes() == b"abcd"
    assert client.post(f'/api/batches/{batch["id"]}/resume', json=body()).status_code == 409
    replacement = create(client)
    assert replacement["id"] != batch["id"] and replacement["project_code"] == batch["project_code"]
    with client.app.state.database.session() as session:
        assert session.get(Batch, batch["id"]).lock_active is False
        assert session.get(Batch, replacement["id"]).lock_active is True


def test_confirm_upgrades_legacy_digest_and_preserves_old_record(upload_client: TestClient) -> None:
    client = upload_client
    batch = create(client, body(size=4))
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    assert finish(client, batch).status_code == 200
    # 先让原图的后台任务结束，再模拟历史库并触发持锁的指纹补算。
    assert client.app.state.jobs.wait_idle()
    file_id = batch["files"][0]["id"]
    with client.app.state.database.session() as session:
        row = session.get(BatchFile, file_id)
        row.fingerprint, row.fingerprint_kind = "f" * 64, "quick"
    describe_all(client, f'/api/batches/{batch["id"]}')
    confirmed = client.post(f'/api/batches/{batch["id"]}/confirm')
    assert confirmed.status_code == 200
    assert confirmed.json()["files"][0]["fingerprint"] == hashlib.sha256(b"abcd").hexdigest()
    with client.app.state.database.session() as session:
        assert session.get(Batch, batch["id"]).payload["legacy_fingerprints"][str(file_id)] == {"value": "f" * 64, "kind": "quick"}
        assert session.get(BatchFile, file_id).fingerprint_kind == "full"


def test_nas_disconnect_pauses_and_requires_relogin_with_offset(upload_client: TestClient, monkeypatch) -> None:
    from app.services.nas import NasSessionExpired

    client = upload_client
    batch = create(client)
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    token = client.cookies.get("nas_workbench_session")
    auth = client.app.state.auth
    fs = auth.pool.get(auth.context(token, "本机").session_id)

    def disconnect(*args, **kwargs):
        raise NasSessionExpired("模拟 NAS 掉线")

    monkeypatch.setattr(fs, "open_write", disconnect)
    assert chunk(client, batch, 1, b"efgh").json()["code"] == "nas_session_expired"
    assert file_path(client, batch).read_bytes() == b"abcd"
    assert chunk(client, batch, 1, b"efgh").status_code == 401
    assert client.post('/api/auth/login', json={"username": "one", "password": "fake"}).status_code == 200
    resumed = client.post(f'/api/batches/{batch["id"]}/resume', json={**body(), **prefix(b"abcd")}).json()
    assert resumed["files"][0]["bytes_received"] == 4
    assert chunk(client, resumed, 1, b"efgh").status_code == 200


def test_precheck_shows_won_and_lost_paths_for_name_and_alias(upload_client: TestClient) -> None:
    with upload_client.app.state.database.session() as session:
        company = CompanyIndustryMap(company_name="甲酒业", aliases=["甲酒"], company_seq=7,
                                     industry_name="食品", industry_seq=2)
        session.add(company)
    for name in ("甲酒业", "甲酒", "乙酒"):
        result = upload_client.post("/api/batches/precheck", json=body(f"P123_{name}_包装")).json()
        assert result["company_id"] == (company.id if name != "乙酒" else None)
        assert result["won_path"] == ("01已中标项目/02食品/07甲酒业" if name != "乙酒" else None)
        assert result["lost_path"] == ("02未中标项目/02食品/07甲酒业" if name != "乙酒" else None)


def test_branch_upload_keeps_folder_and_affiliation_on_resume(upload_client: TestClient) -> None:
    client = upload_client
    with client.app.state.database.session() as session:
        parent = CompanyIndustryMap(company_name="茅台", aliases=["茅台文旅"], company_seq=1,
                                    industry_name="酒业", industry_seq=1)
        other = CompanyIndustryMap(company_name="文旅集团", aliases=["茅台文旅"], company_seq=1,
                                   industry_name="旅游", industry_seq=2)
        session.add_all([parent, other])
    ambiguous = body("P002_茅台文旅_礼盒")
    assert client.post("/api/batches/precheck", json=ambiguous).json()["company_id"] is None
    selected = client.post("/api/batches/precheck", json={**ambiguous, "company_id": other.id}).json()
    assert selected["won_path"] == "01已中标项目/02旅游/01文旅集团"
    folder = "P001_茅台酱酒西南分部_包装"
    payload = body(folder)
    preview = client.post("/api/batches/precheck", json=payload).json()
    assert preview["company_id"] is None and not any(i["level"] == "block" for i in preview["issues"])
    assert client.post("/api/batches", json={**payload, "company_id": 9999}).json()["code"] == "company_not_found"
    batch = create(client, {**payload, "company_id": parent.id, "won": False})
    assert batch["company_id"] == parent.id
    assert batch["original_folder_name"] == folder
    assert batch["folder_name"] == "P001-茅台酱酒西南分部-包装"
    assert batch["recommended_path"] == "02未中标项目/01酒业/01茅台"
    resume_url = f'/api/batches/precheck?resume_id={batch["id"]}'
    assert client.post(resume_url, json=payload).json()["company_id"] == parent.id
    assert client.post(resume_url, json={**payload, "company_id": None}).json()["code"] == "company_mismatch"
    assert client.post(f'/api/batches/{batch["id"]}/pause').status_code == 200
    resumed = client.post(f'/api/batches/{batch["id"]}/resume', json=payload)
    assert resumed.status_code == 200 and resumed.json()["company_id"] == parent.id


def test_deferred_company_and_later_exact_alias(upload_client: TestClient) -> None:
    client = upload_client
    with client.app.state.database.session() as session:
        parent = CompanyIndustryMap(company_name="茅台", aliases=["酒旅"], company_seq=1,
                                    industry_name="酒业", industry_seq=1)
        session.add(parent)
    auto = create(client, body("P001_酒旅_礼盒"))
    assert auto["company_id"] == parent.id
    deferred = create(client, {**body("P002_茅台_包装"), "company_id": None})
    assert deferred["company_id"] is None and deferred["recommended_path"] is None
    unseen = create(client, body("P003_文旅分部_包装"))
    assert unseen["company_id"] is None
    with client.app.state.database.session() as session:
        session.get(CompanyIndustryMap, parent.id).aliases = ["文旅分部"]
        session.add(CompanyIndustryMap(company_name="酒旅", aliases=[], company_seq=1,
                                       industry_name="旅游", industry_seq=2))
    for batch, expected in [(auto, parent.id), (deferred, None), (unseen, parent.id)]:
        response = client.post(f'/api/batches/precheck?resume_id={batch["id"]}', json=body(batch["folder_name"]))
        assert response.status_code == 200 and response.json()["company_id"] == expected


def slow_nas_write(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[Event, Event]:
    auth = client.app.state.auth
    fs = auth.pool.get(auth.context(client.cookies.get(COOKIE_NAME), "原设备").session_id)
    started, release = Event(), Event()
    original_open = fs.open_write

    def slow_open(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return original_open(*args, **kwargs)

    monkeypatch.setattr(fs, "open_write", slow_open)
    return started, release


def test_other_user_can_log_in_and_queue_but_cannot_write_while_first_uploads(upload_client: TestClient, monkeypatch) -> None:
    client = upload_client
    batch = create(client, body(size=4))
    started, release = slow_nas_write(client, monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(chunk, client, batch, 0, b"abcd")
        try:
            assert started.wait(5)

            def send_other_device():
                # 不进入 lifespan，复用已启动的同一应用。
                other = TestClient(client.app)
                assert other.post("/api/auth/login", json={"username": "two", "password": "fake"}).status_code == 200
                another = create(other, body("P002_另一企业_项目", size=4))
                assert another["queued"] and another["queue_ahead"] == 1
                assert another["queue_reason"] == "项目上传与指纹校验"
                assert chunk(other, another, 0, b"efgh").status_code == 409
                assert finish(other, another).status_code == 409
                assert not file_path(other, another).parent.parent.exists()
                return other, another

            other, another = workers.submit(send_other_device).result(timeout=5)
            assert not first.done()
        finally:
            release.set()
        assert first.result(timeout=5).json()["bytes_received"] == 4
    assert file_path(client, batch).read_bytes() == b"abcd"
    state = f'/api/batches/{another["id"]}/upload-state'
    assert other.get(state, headers=headers(another)).json()["queued"]
    assert finish(client, batch).json()["status"] == "已暂存"
    assert not other.get(state, headers=headers(another)).json()["queued"]
    assert chunk(other, another, 0, b"efgh").json()["bytes_received"] == 4
    assert file_path(other, another).read_bytes() == b"efgh"


def test_terminate_waits_for_running_chunk_and_preserves_written_data(upload_client: TestClient, monkeypatch) -> None:
    client = upload_client
    batch = create(client, body(size=8))
    started, release = slow_nas_write(client, monkeypatch)
    asked_to_terminate = Event()
    upload = client.app.state.upload
    original_terminate = upload.terminate

    def observed_terminate(*args, **kwargs):
        asked_to_terminate.set()
        return original_terminate(*args, **kwargs)

    monkeypatch.setattr(upload, "terminate", observed_terminate)
    with ThreadPoolExecutor(max_workers=2) as workers:
        receiving = workers.submit(chunk, client, batch, 0, b"abcd")
        try:
            assert started.wait(5)
            ending = workers.submit(client.post, f'/api/batches/{batch["id"]}/cancel', json={"reason": "终止测试"})
            assert asked_to_terminate.wait(5)
            assert not ending.done()
        finally:
            release.set()
        assert receiving.result(timeout=5).status_code == 200
        assert ending.result(timeout=5).json()["status"] == "已终止"
    assert chunk(client, batch, 1, b"efgh").status_code == 409
    assert file_path(client, batch).read_bytes() == b"abcd"


def test_logout_during_chunk_does_not_confirm_uncommitted_offset(upload_client: TestClient, monkeypatch) -> None:
    client = upload_client
    batch = create(client, body(size=8))
    assert chunk(client, batch, 0, b"abcd").status_code == 200
    started, release = slow_nas_write(client, monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as workers:
        receiving = workers.submit(chunk, client, batch, 1, b"junk")
        try:
            assert started.wait(5)
            logout = workers.submit(client.post, "/api/auth/logout")
            assert logout.result(timeout=5).status_code == 200
            # 会话已撤销，但底层 NAS 写入还未退出。此时仍不能提前放行下一位。
            other = TestClient(client.app)
            assert other.post("/api/auth/login", json={"username": "two", "password": "fake"}).status_code == 200
            queued = create(other, body("P002_另一企业_项目"))
            assert queued["queued"] and queued["queue_ahead"] == 1
        finally:
            release.set()
        assert receiving.result(timeout=5).status_code == 401
    assert not other.get(f'/api/batches/{queued["id"]}/upload-state').json()["queued"]
    assert other.post(f'/api/batches/{queued["id"]}/pause', headers=headers(queued)).status_code == 200
    assert client.post("/api/auth/login", json={"username": "one", "password": "fake"}).status_code == 200
    resumed = client.post(f'/api/batches/{batch["id"]}/resume', json={**body(size=8), **prefix(b"abcd")}).json()
    assert resumed["files"][0]["bytes_received"] == 4
    assert file_path(client, batch).read_bytes() == b"abcd"
    assert chunk(client, resumed, 1, b"efgh").status_code == 200
    done = finish(client, resumed).json()
    assert done["files"][0]["fingerprint"] == hashlib.sha256(b"abcdefgh").hexdigest()


@pytest.mark.parametrize("finished", [False, True])
@pytest.mark.parametrize("provide_proof", [False, True])
def test_resume_changed_bytes_require_restart(upload_client: TestClient, finished: bool, provide_proof: bool) -> None:
    client = upload_client
    payload = body(size=4 if finished else 8)
    payload["files"].append({"rel_path": "01定稿文件/说明.txt", "size": 1, "mtime": 1})
    batch = create(client, payload)
    assert chunk(client, batch, 0, b"AAAA").status_code == 200
    if finished:
        assert finish(client, batch).status_code == 200
    assert client.post(f'/api/batches/{batch["id"]}/pause', headers=headers(batch)).status_code == 200
    assert client.app.state.jobs.wait_idle()
    url = f'/api/batches/{batch["id"]}/resume'
    request = {**payload, **(prefix(b"BBBB") if provide_proof else {})}
    preview = client.post(url, json=request).json()
    assert preview["differences"]["changed"] == ["单品/图片.JPG"]
    assert file_path(client, batch).read_bytes() == b"AAAA"
    stale = client.post(url, json={**request, "accept_changes": True, "confirmed_differences": {}}).json()
    assert stale["differences"] == preview["differences"] and stale["upload_token"] is None
    assert file_path(client, batch).read_bytes() == b"AAAA"
    resumed = client.post(url, json={**request, "accept_changes": True, "confirmed_differences": preview["differences"]}).json()
    assert resumed["files"][0]["bytes_received"] == 0
    assert chunk(client, resumed, 0, b"BBBB").status_code == 200
    expected = b"BBBB"
    if not finished:
        assert chunk(client, resumed, 1, b"2222").status_code == 200
        expected += b"2222"
    assert finish(client, resumed).json()["files"][0]["fingerprint"] == hashlib.sha256(expected).hexdigest()
    assert file_path(client, batch).read_bytes() == expected


def test_historical_create_replay_preserves_number_and_requires_proven_resume(upload_client: TestClient) -> None:
    client = upload_client
    payload = {**body("H-企业-历史"), "historical_year": 2025}
    same = {"Idempotency-Key": "a-single-create-intent"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(lambda _: client.post("/api/batches", json=payload, headers=same), range(2)))
    assert all(response.status_code == 200 for response in attempts)
    created, replayed = sorted((response.json() for response in attempts), key=lambda batch: batch["upload_token"] is None)
    assert created["id"] == replayed["id"] and created["project_code"] == "H2025-0001"
    assert created["upload_token"] and replayed["upload_token"] is None
    assert chunk(client, created, 0, b"abcd").status_code == 200

    replay = client.post("/api/batches", json={**payload, "files": list(reversed(payload["files"]))}, headers=same)
    assert replay.json()["upload_token"] is None and replay.json()["files"][0]["bytes_received"] == 4
    assert client.post("/api/batches", json={**payload, "won": False}, headers=same).json()["code"] == "upload_intent_changed"
    resume_path = f'/api/batches/{created["id"]}/resume'
    different = client.post(resume_path, json={**payload, **prefix(b"xxxx")}).json()
    assert different["upload_token"] is None and different["differences"]["changed"]
    resumed = client.post(resume_path, json={**payload, **prefix(b"abcd")}).json()
    assert resumed["id"] == created["id"] and resumed["upload_token"] and resumed["upload_token"] != created["upload_token"]
    with client.app.state.database.session() as session:
        stored = session.get(Batch, created["id"]).payload
        assert all(secret not in str(stored) for secret in (same["Idempotency-Key"], created["upload_token"], resumed["upload_token"]))
    second = client.post("/api/batches", json=payload, headers={"Idempotency-Key": "new-intent"}).json()
    assert second["project_code"] == "H2025-0002"
    assert client.post("/api/auth/login", json={"username": "two", "password": "fake"}).status_code == 200
    independent = client.post("/api/batches", json=payload, headers=same).json()
    assert independent["project_code"] == "H2025-0003"
