"""临时目录恢复限于首写，写入后的文件版本必须与增量摘要对应。"""
import hashlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import BatchFile, CatalogFile, Project
from app.services.auth.service import COOKIE_NAME
from app.services.nas import Access, LocalFs, Region
from app.services.nas.factory import create_paths
from test_ingest import app_for, progress, start
from test_two_stage_review import Flow
from test_upload import body, chunk, create, file_path, finish, headers, upload_client


def user_fs(client):
    auth = client.app.state.auth
    return auth.pool.get(auth.context(client.cookies.get(COOKIE_NAME), "本机").session_id)


def test_repaired_upload_survives_two_reviews_and_publication(settings, tmp_path, monkeypatch):
    app = app_for(settings, tmp_path)
    original = LocalFs._open_for_append
    removed = []

    def lose_empty_dir(fs, path, offset):
        if not removed and path.endswith("/单品/杯.jpg"):
            fs._path(path).parent.rmdir()
            removed.append(path)
        return original(fs, path, offset)

    monkeypatch.setattr(LocalFs, "_open_for_append", lose_empty_dir)
    with TestClient(app) as client:
        flow = Flow(client, ["单品/杯.jpg", "套装/茶具.jpg", "中间过程文件/草稿.jpg"])
        assert len(removed) == 1 and len(flow.products) == 2
        start(flow)
        assert app.state.jobs.wait_idle(15)
        result = progress(flow)
        assert result["status"] == "已入库" and result["vectors_ready"] == 2
        with app.state.database.session() as session:
            project = session.scalar(select(Project))
            root = settings.paths.dev_nas_dir / create_paths(settings).join(Region.FORMAL, project.current_path)
            rows = list(session.scalars(select(CatalogFile).where(CatalogFile.project_id == project.id)))
            assert len(rows) == 3
            for row in rows:
                assert row.fingerprint_kind == "full"
                assert hashlib.sha256((root / row.rel_path).read_bytes()).hexdigest() == row.fingerprint


def test_missing_empty_parent_and_empty_file_recover_once(upload_client):
    client = upload_client
    request = body(size=4)
    extra = "04授权文件/目录/空.txt"
    request["files"].append({"rel_path": extra, "size": 0, "mtime": 0})
    batch = create(client, request)
    main, empty = file_path(client, batch), file_path(client, batch, extra)
    main.parent.rmdir()
    empty.parent.rmdir()
    empty.parent.parent.rmdir()
    for file in batch["files"]:
        base = f"/api/batches/{batch['id']}/files/{file['id']}"
        data = b"" if file["rel_path"] == extra else b"abcd"
        if data:
            assert client.put(base + "/chunks/0", headers=headers(batch), content=data).is_success
        result = client.post(base + "/complete?compact=true", headers=headers(batch))
        assert result.is_success, result.text
        assert result.json()["file"]["fingerprint"] == hashlib.sha256(data).hexdigest()
    assert result.json()["batch_status"] == "已暂存"
    assert main.read_bytes() == b"abcd" and empty.read_bytes() == b""


def test_missing_handle_version_forces_one_full_read_even_after_valid_later_chunk(upload_client, monkeypatch):
    client = upload_client
    batch = create(client, body(size=8))
    fs = user_fs(client)
    with monkeypatch.context() as patch:
        patch.setattr(fs, "_written_stat", lambda stream: None)
        assert chunk(client, batch, 0, b"abcd").is_success
    assert chunk(client, batch, 1, b"efgh").is_success
    import app.services.upload.service as service
    read = service.fingerprint
    calls = []

    def count_read(fs, path, size):
        calls.append(size)
        return read(fs, path, size)

    monkeypatch.setattr(service, "fingerprint", count_read)
    result = finish(client, batch)
    assert result.is_success and calls == [8]
    assert result.json()["files"][0]["fingerprint"] == hashlib.sha256(b"abcdefgh").hexdigest()


@pytest.mark.parametrize("complete", [False, True])
def test_do_not_recreate_a_directory_containing_earlier_uploads(upload_client, tmp_path, complete):
    client = upload_client
    request = body(size=4)
    request["files"].append({"rel_path": "单品/第二张.JPG", "size": 4, "mtime": 2})
    batch = create(client, request)
    first, second = batch["files"]
    assert chunk(client, batch, 0, b"abcd").is_success
    if complete:
        assert finish(client, batch).is_success
    parent = file_path(client, batch, first["rel_path"]).parent
    parent.rename(tmp_path / "moved")
    base = f"/api/batches/{batch['id']}/files/{second['id']}"
    result = client.put(base + "/chunks/0", headers=headers(batch), content=b"efgh")
    assert result.status_code == 409 and result.json()["code"] == "file_size_mismatch"
    assert not parent.exists()
    assert (tmp_path / "moved" / first["rel_path"].split("/")[-1]).read_bytes() == b"abcd"


@pytest.mark.parametrize("problem", ["removed_root", "denied", "file", "symlink", "missing_prefix"])
def test_do_not_recreate_project_or_overwrite_other_paths(upload_client, tmp_path, problem):
    client = upload_client
    batch = create(client, body(size=8))
    path = file_path(client, batch)
    parent = path.parent
    original = tmp_path / "original"
    if problem == "removed_root":
        parent.parent.rename(original)
    elif problem == "missing_prefix":
        assert chunk(client, batch, 0, b"abcd").is_success
        parent.rename(original)
    else:
        parent.rmdir()
        if problem == "denied":
            user_fs(client).permissions[Region.TEMP] = Access.READ
        elif problem == "file":
            parent.write_bytes(b"existing")
        else:
            original.mkdir()
            try:
                parent.symlink_to(original, target_is_directory=True)
            except PermissionError:
                pytest.skip("当前系统未授予创建测试目录链接的权限")
    result = chunk(client, batch, int(problem == "missing_prefix"), b"efgh")
    assert not result.is_success
    if problem == "file":
        assert parent.read_bytes() == b"existing"
    elif problem == "symlink":
        assert parent.is_symlink() and not list(original.iterdir())
    else:
        assert not parent.exists()
    if problem == "missing_prefix":
        assert (original / path.name).read_bytes() == b"abcd"
    if problem == "removed_root":
        assert not parent.parent.exists()


@pytest.mark.parametrize("change", ["swap", "edit", "remove_parent"])
def test_after_close_change_cannot_stage_wrong_hash_or_replay(upload_client, tmp_path, monkeypatch, change):
    client = upload_client
    batch = create(client, body(size=4))
    path = file_path(client, batch)
    fs = user_fs(client)
    original_open = fs._open_raw
    other = tmp_path / "other"
    opens = []

    class ChangeOnClose:
        def __init__(self, raw):
            self.raw = raw

        def __getattr__(self, key):
            return getattr(self.raw, key)

        def close(self):
            self.raw.close()
            if change == "swap":
                other.write_bytes(b"XXXX")
                other.replace(path)
            elif change == "edit":
                path.write_bytes(b"XXXX")
            else:
                path.parent.rename(other)

    def opened(name, mode):
        raw = original_open(name, mode)
        if mode == "ab":
            opens.append(name)
            return ChangeOnClose(raw)
        return raw

    monkeypatch.setattr(fs, "_open_raw", opened)
    written = chunk(client, batch, 0, b"abcd")
    if change == "remove_parent":
        assert written.status_code == 404
        assert not path.parent.exists() and (other / path.name).read_bytes() == b"abcd"
    else:
        assert written.is_success and path.read_bytes() == b"XXXX"
        result = finish(client, batch)
        assert result.status_code == 409 and result.json()["code"] == "fingerprint_unverified"
    assert len(opens) == 1 and not fs._streams
    with client.app.state.database.session() as session:
        file = session.get(BatchFile, batch["files"][0]["id"])
        assert not file.fingerprint and file.upload_status != "done"
        assert file.bytes_received == (0 if change == "remove_parent" else 4)
