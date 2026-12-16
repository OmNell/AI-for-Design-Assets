"""一次性 ZIP 只包含登录人有权读取的文件，ZIP 与状态回执必须一致。"""
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi import Request
from sqlalchemy import select

from app.api.catalog import bundle_download
from app.db.models import AccessLog, CatalogFile, Oplog
from app.errors import AppError
from app.services.auth.service import COOKIE_NAME
from app.services.catalog.locator import CHUNK_SIZE
from test_catalog_access import published  # noqa: F401
from test_nas_browser import browser, login  # noqa: F401

URL = "/api/download-bundles"


def request_bundle(flow, body):
    created = flow.call("one", "POST", URL, body)
    assert created.status_code == 200, created.text
    return URL + "/" + created.json()["token"]


def test_whole_project_is_scoped_and_read_only(published):
    flow, project, root, files, *_ = published
    (root / "未登记的文件").write_bytes(b"private")
    body = {"kind": "project", "project_id": project.id}
    assert flow.call("other", "POST", URL, body).status_code == 403
    path = request_bundle(flow, body)
    assert flow.call("admin", "GET", path + "/status").status_code == 404
    assert flow.call("admin", "GET", path).status_code == 404
    data = flow.call("one", "GET", path)
    assert data.status_code == 200 and data.headers["content-type"] == "application/zip"
    assert "no-store" in data.headers["cache-control"]
    assert "filename*=UTF-8" in data.headers["content-disposition"]
    with ZipFile(BytesIO(data.content)) as archive:
        assert archive.testzip() is None
        assert {name for name in archive.namelist() if not name.endswith("/")} == {
            project.folder_name + "/" + rel for rel in files}
        assert project.folder_name + "/02设计方案/" in archive.namelist()
        assert project.folder_name + "/中间过程文件/" in archive.namelist()
        for rel in files:
            assert archive.read(project.folder_name + "/" + rel) == (root / rel).read_bytes()
    result = flow.call("one", "GET", path + "/status").json()
    assert result["status"] == "sent" and result["processed"] == result["total"] == len(files)
    assert flow.call("one", "GET", path).status_code == 409
    with flow.client.app.state.database.session() as session:
        requests = list(session.scalars(select(Oplog).where(Oplog.action == "申请打包下载").order_by(Oplog.id)))
        assert [row.result for row in requests] == ["失败", "已受理"]
        assert requests[0].object_id is None and requests[1].object_id == str(project.id)
        assert requests[1].after == {"kind": "project", "files": len(files)}
        logs = list(session.scalars(select(AccessLog).where(AccessLog.kind == "download")))
        assert {row.target_id for row in logs if row.delivery == "sent"} == {f.id for f in files.values()}


def test_selection_validates_ids_and_reports_changed_content(published):
    flow, project, root, files, *_ = published
    first, second = list(files.values())[:2]
    body = {"kind": "selection", "project_id": project.id}
    for ids in ([], ["1"], [True], [-1]):
        assert flow.call("one", "POST", URL, {**body, "file_ids": ids}).status_code == 422
    assert flow.call("one", "POST", URL, {**body, "file_ids": [first.id, 100000]}).status_code == 409
    path = request_bundle(flow, {**body, "file_ids": [first.id, first.id, second.id]})
    (root / first.rel_path).write_bytes(b"changed")
    data = flow.call("one", "GET", path)
    assert data.status_code == 200
    with ZipFile(BytesIO(data.content)) as archive:
        assert set(archive.namelist()) == {project.folder_name + "/" + second.rel_path, "下载未完成说明.txt"}
        assert first.rel_path in archive.read("下载未完成说明.txt").decode("utf-8-sig")
    result = flow.call("one", "GET", path + "/status").json()
    assert result["status"] == "partial" and result["failed"] == 1 and result["total"] == 2
    with flow.client.app.state.database.session() as session:
        assert session.scalar(select(AccessLog).where(AccessLog.target_id == first.id,
            AccessLog.kind == "download")).outcome == "content_changed"


def test_preexisting_flat_file_wins_over_new_empty_directory(published):
    flow, project, root, files, *_ = published
    legacy = root / "中间过程文件"
    if legacy.is_dir():
        legacy.rmdir()
    item = files["01定稿文件/中文设计.ai"]
    (root / item.rel_path).rename(legacy)
    with flow.client.app.state.database.session() as session:
        row = session.get(CatalogFile, item.id)
        row.rel_path, row.category, row.physical_rel_path = legacy.name, "other", None
    path = request_bundle(flow, {"kind": "project", "project_id": project.id})
    with ZipFile(BytesIO(flow.call("one", "GET", path).content)) as archive:
        name = project.folder_name + "/" + legacy.name
        assert archive.read(name) == legacy.read_bytes()
        assert name + "/" not in archive.namelist()


def test_bundle_rechecks_current_member_and_switch(published, monkeypatch):
    flow, project, _, files, *_ = published
    item = next(iter(files.values()))
    body = {"kind": "selection", "project_id": project.id, "file_ids": [item.id]}
    path = request_bundle(flow, body)
    with flow.client.app.state.database.session() as session:
        session.get(CatalogFile, item.id).status = "voided"
    assert flow.call("one", "GET", path).status_code == 409
    assert flow.call("one", "GET", path + "/status").json()["status"] == "failed"

    path = request_bundle(flow, {"kind": "project", "project_id": project.id})
    features = flow.client.app.state.auth.features
    original = features.require

    def deny(session, *keys, **kwargs):
        if "catalog.download" in keys:
            raise AppError("feature_disabled", "已停用", 403)
        return original(session, *keys, **kwargs)

    monkeypatch.setattr(features, "require", deny)
    assert flow.call("one", "GET", path).status_code == 403
    assert flow.call("one", "GET", path + "/status").json()["message"] == "已停用"
    assert flow.call("one", "POST", URL, body).status_code == 403


def test_nas_selection_keeps_paths_and_rechecks_nas_access(browser):
    client, root = browser
    login(client)
    for rel in ("../私密", "_工作台备份/不可选", "/绝对路径", "工作台临时区/不可选"):
        assert client.post(URL, json={"kind": "nas", "paths": [rel]}).status_code == 403
    paths = ["a/稿件.psd", "b/稿件.psd", "丢失.psd"]
    for rel in paths:
        (root / rel).parent.mkdir(exist_ok=True)
        (root / rel).write_text(rel)
    created = client.post(URL, json={"kind": "nas", "paths": [*paths, paths[0]]})
    assert created.status_code == 200, created.text
    path = URL + "/" + created.json()["token"]
    (root / paths[-1]).unlink()
    data = client.get(path)
    assert data.status_code == 200
    with ZipFile(BytesIO(data.content)) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {*paths[:2], "下载未完成说明.txt"}
        for rel in paths[:2]:
            assert archive.read(rel).decode() == rel
    assert client.get(path + "/status").json()["status"] == "partial"
    with client.app.state.database.session() as session:
        logs = list(session.scalars(select(AccessLog).where(AccessLog.kind == "nas_download")))
        assert {log.target_path for log in logs if log.delivery == "sent"} == set(paths[:2])


def test_slow_browser_does_not_hold_compute_queue_or_mark_interrupted_zip_sent(published):
    flow, project, *_ = published
    app = flow.client.app
    token = request_bundle(flow, {"kind": "project", "project_id": project.id}).rsplit("/", 1)[1]
    login_context = app.state.auth.context(flow.cookies["one"], "test")
    request = Request({"type": "http", "app": app})
    # 响应已经核验并打开第一个文件，但浏览器仍未取走数据。
    response = bundle_download(token, request, login_context)
    ticket = object()
    try:
        assert app.state.auth.compute.request(ticket, "测试上传")
        assert app.state.auth.pool.is_pinned(login_context.session_id)
        assert flow.call("one", "POST", URL, {"kind": "project", "project_id": project.id}).status_code == 409
    finally:
        app.state.auth.compute.release(ticket)
        response.close()
    assert not app.state.auth.pool.is_pinned(login_context.session_id)
    assert app.state.catalog.bundles.status(token, login_context).status == "failed"
    with app.state.database.session() as session:
        log = session.scalar(select(AccessLog).where(AccessLog.kind == "download"))
        assert log.delivery == "interrupted"


def test_truncated_file_during_stream_cannot_produce_a_completed_zip(browser):
    client, root = browser
    login(client)
    source = root / "长文件.bin"
    source.write_bytes(b"x" * (CHUNK_SIZE * 3))
    token = client.post(URL, json={"kind": "nas", "paths": [source.name]}).json()["token"]
    app = client.app
    context = app.state.auth.context(client.cookies[COOKIE_NAME], "test")
    service = app.state.catalog.bundles
    task = service.claim(token, context)
    chunks = service.stream(task, context, "test", app.state.nas_browser)
    try:
        assert next(chunks).startswith(b"PK")
        assert len(next(chunks)) == CHUNK_SIZE
        source.write_bytes(b"")
        with pytest.raises(OSError, match="传输中断"):
            list(chunks)
    finally:
        chunks.close()
        service.finish(task, False)
    assert service.status(token, context).status == "failed"
    with app.state.database.session() as session:
        row = session.scalar(select(AccessLog).where(AccessLog.kind == "nas_download"))
        assert row.delivery == "interrupted"
