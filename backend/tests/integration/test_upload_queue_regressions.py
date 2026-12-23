from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.db.models import Batch
from app.services.auth.service import COOKIE_NAME
from test_upload import body, chunk, create, file_path, finish, headers, upload_client


def fail_commit(session: Session) -> None:
    raise RuntimeError("模拟事务提交失败")


@pytest.mark.parametrize("operation", ["chunk", "complete"])
def test_failed_preparation_releases_io_and_pause_allows_next_upload(
    upload_client: TestClient, monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    client = upload_client
    service = client.app.state.upload
    batch = create(client, body(size=4))
    waiting = create(client, body("P002-企业-等待项目", size=4))
    assert waiting["queued"]
    if operation == "complete":
        assert chunk(client, batch, 0, b"abcd").is_success

    batch_id = batch["id"]
    sid = service._pinned[batch_id]
    original = service._file_context

    def fail_at_exit(session, *args, **kwargs):
        result = original(session, *args, **kwargs)
        event.listen(session, "before_commit", fail_commit, once=True)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(service, "_file_context", fail_at_exit)
        with pytest.raises(RuntimeError, match="模拟事务提交失败"):
            if operation == "chunk":
                chunk(client, batch, 0, b"abcd")
            else:
                finish(client, batch)

    assert batch_id not in service._writing
    assert service.compute.owns(batch_id) and service.auth.pool.is_pinned(sid)
    if operation == "chunk":
        assert not file_path(client, batch).exists()
    else:
        assert file_path(client, batch).read_bytes() == b"abcd"
    paused = client.post(f"/api/batches/{batch_id}/pause", headers=headers(batch))
    assert paused.json()["status"] == "上传中断"
    assert not service.auth.pool.is_pinned(sid)
    assert not service.compute.owns(batch_id)
    state = client.get(f'/api/batches/{waiting["id"]}/upload-state', headers=headers(waiting))
    assert not state.json()["queued"]
    assert chunk(client, waiting, 0, b"efgh").is_success
    assert finish(client, waiting).json()["status"] == "已暂存"


def test_rolled_back_batch_id_reused_by_other_uploader_uses_own_nas_session(
    upload_client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = upload_client
    service = client.app.state.upload
    other = TestClient(client.app)
    assert other.post("/api/auth/login", json={"username": "two", "password": "fake"}).is_success
    first_sid = service.auth.context(client.cookies.get(COOKIE_NAME), "本机").session_id
    other_sid = service.auth.context(other.cookies.get(COOKIE_NAME), "本机").session_id
    original = service._snapshot
    rolled_back = []

    def fail_at_exit(session, batch, *args, **kwargs):
        rolled_back.append(batch.id)
        assert service._pinned[batch.id] == first_sid
        event.listen(session, "before_commit", fail_commit, once=True)
        return original(session, batch, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_snapshot", fail_at_exit)
        with pytest.raises(RuntimeError, match="模拟事务提交失败"):
            create(client, body(size=4))

    batch_id, = rolled_back
    with service.database.session() as session:
        assert session.get(Batch, batch_id) is None
    assert not service.compute.owns(batch_id)
    assert batch_id not in service._active and batch_id not in service._activity
    assert batch_id not in service._pinned and not service.auth.pool.is_pinned(first_sid)
    new = create(other, body("P002-企业-另一项目", size=4))
    assert new["id"] == batch_id and not new["queued"]
    assert service._pinned[batch_id] == other_sid
    assert chunk(other, new, 0, b"abcd").is_success
    assert finish(other, new).json()["status"] == "已暂存"
    # 缩略图任务可独立持有新账号的会话，上传批次自身应已释放。
    assert batch_id not in service._pinned and not service.auth.pool.is_pinned(first_sid)
