"""隔离的正式资产、实时目录及审核材料预览。"""
import hashlib
from io import BytesIO

from PIL import Image
from sqlalchemy import select

from app.db.models import AccessLog, Batch, CatalogFile, HistoryVersion, Link, Project, Setting
from app.services import file_preview
from app.services.catalog import locator
from app.services.features import KEY
from app.services.nas import Region
from app.services.nas.factory import create_paths
from test_catalog_access import published
from test_nas_browser import BASE, browser, login
from test_postop_drafts import formal, upload


def pdf(color="red"):
    with BytesIO() as output, Image.new("RGB", (40, 30), color) as image:
        image.save(output, "PDF")
        return output.getvalue()


def add_file(client, project_id, path, data):
    config = client.app.state.auth.config
    with client.app.state.database.session() as session:
        project = session.get(Project, project_id)
        target = config.paths.dev_nas_dir / create_paths(config).join(Region.FORMAL, project.current_path, path)
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(data)
        row = CatalogFile(project_id=project_id, rel_path=path, category=path.split("/")[0], size=len(data),
                          fingerprint=hashlib.sha256(data).hexdigest(), mtime=int(target.stat().st_mtime * 1000))
        session.add(row)
        session.flush()
        session.add(Link(link_id=f"preview-test-{row.id}", kind="file", target_id=row.id))
        return row.id, target


def disable(client, *keys):
    with client.app.state.database.session() as session:
        setting = session.scalar(select(Setting).where(Setting.key == KEY)) or Setting(key=KEY, encrypted=False)
        setting.value = {"revision": 1, "flags": dict.fromkeys(keys, False)}
        session.add(setting)


def assert_pdf(response, expected):
    assert response.status_code == 200
    assert response.content == expected
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in response.headers["cache-control"]


def test_catalog_document_permission_fingerprint_history_and_audit(published):
    flow, project, *_ = published
    data = pdf()
    path = "02设计方案/提案/确认稿.PDF"
    file_id, target = add_file(flow.client, project.id, path, data)
    base = f"/api/projects/{project.id}"
    rows = flow.call("one", "GET", base + "/files").json()
    row = next(row for row in rows if row["id"] == file_id)
    assert row["can_preview"] and not row["is_image"] and not row["remix_shared"]
    info = flow.call("one", "GET", f"/api/files/{file_id}/check?purpose=preview").json()
    assert info["can_preview"] and not info["is_image"]
    url = info["url"]
    assert flow.call("other", "GET", url).status_code == 403
    assert_pdf(flow.call("one", "GET", url), data)
    assert flow.call("one", "GET", url + "&original=true").status_code == 415
    assert flow.call("one", "GET", url + "&size=300").status_code == 415
    changed = pdf("blue")
    target.write_bytes(changed)
    assert flow.call("one", "GET", url).json()["code"] == "content_changed"
    current = flow.call("one", "GET", url + "&allow_changed=true")
    assert_pdf(current, changed)
    assert current.headers["X-Asset-Warning"] == "content_changed"
    disable(flow.client, "catalog.download")
    assert flow.call("one", "GET", url + "&allow_changed=true").status_code == 403
    with flow.client.app.state.database.session() as session:
        outcomes = set(session.scalars(select(AccessLog.outcome).where(
            AccessLog.kind == "preview", AccessLog.target_id == file_id)))
        assert {"nas_permission_denied", "allowed", "content_changed", "warning", "feature_disabled"} <= outcomes
        session.add(HistoryVersion(project_id=project.id, file_id=file_id, old_fingerprint=hashlib.sha256(data).hexdigest(),
                                   old_rel_path=path, new_rel_path="历史/" + path, reason="已替换"))
    history, = flow.call("one", "GET", base).json()["history"]
    assert history["can_preview"]


def test_catalog_rejects_oversize_before_hashing_and_keeps_download(published, monkeypatch):
    flow, project, *_ = published
    data = pdf()
    file_id, target = add_file(flow.client, project.id, "02设计方案/大稿.pdf", data)
    with target.open("r+b") as stream:
        stream.truncate(file_preview.MAX_DOCUMENT_BYTES + 1)
    url = f"/api/files/{file_id}"

    def unexpected_read(*args):
        raise AssertionError("超限文件不应完整读入")

    with monkeypatch.context() as patch:
        patch.setattr(locator, "_measure", unexpected_read)
        assert flow.call("other", "GET", url + "/preview").status_code == 403
        assert flow.call("one", "GET", url + "/preview").status_code == 413
    target.write_bytes(data)
    assert flow.call("one", "GET", url + "/download").content == data


def test_nas_pdf_requires_download_permission_and_rejects_invalid_or_large_files(browser):
    client, root = browser
    login(client)
    data = pdf()
    (root / "稿.pdf").write_bytes(data)
    (root / "伪造.pdf").write_bytes(b"<html>invalid</html>")
    with (root / "大文件.pdf").open("wb") as stream:
        stream.truncate(file_preview.MAX_DOCUMENT_BYTES + 1)
    assert not client.get(BASE + "/info", params={"path": ""}).json()["can_preview"]
    assert client.get(BASE + "/info", params={"path": "稿.pdf"}).json()["can_preview"]
    assert_pdf(client.get(BASE + "/preview", params={"path": "稿.pdf"}), data)
    assert client.get(BASE + "/preview", params={"path": "伪造.pdf"}).status_code == 415
    assert client.get(BASE + "/preview", params={"path": "大文件.pdf"}).status_code == 413
    assert client.get(BASE + "/preview", params={"path": "稿.pdf", "size": 300}).status_code == 415
    disable(client, "nas.download")
    assert client.get(BASE + "/preview", params={"path": "稿.pdf"}).status_code == 403
    with client.app.state.database.session() as session:
        row = session.scalar(select(AccessLog).where(AccessLog.target_path == "稿.pdf"))
        assert row.kind == "nas_preview" and row.outcome == "allowed"


def test_office_is_converted_in_queue_and_rechecks_access(browser, monkeypatch):
    client, root = browser
    login(client)
    disable(client, "nas.download")
    converted = pdf()
    compute = client.app.state.auth.compute

    def convert(name, content):
        assert compute.owns(compute._local.ticket)
        assert content == b"office"
        if name == "改权限.xlsx":
            disable(client, "nas.preview", "nas.download")
        return converted

    monkeypatch.setattr(file_preview, "preview_document", convert)
    for ext in ("doc", "docx", "ppt", "pptx", "xls", "xlsx", "odt", "ods", "odp", "rtf"):
        name = f"演示.{ext}"
        (root / name).write_bytes(b"office")
        assert client.get(BASE + "/info", params={"path": name}).json()["can_preview"]
        assert_pdf(client.get(BASE + "/preview", params={"path": name}), converted)
        assert client.get(BASE + "/download", params={"path": name}).status_code == 403
    (root / "改权限.xlsx").write_bytes(b"office")
    assert client.get(BASE + "/preview", params={"path": "改权限.xlsx"}).status_code == 403
    assert not hasattr(compute._local, "ticket")


def test_image_material_formats_render_jpeg_without_expanding_main_image_formats(browser):
    client, root = browser
    login(client)
    for ext in ("bmp", "GIF", "webp", "tiff", "tif"):
        name = f"产品.{ext}"
        with Image.new("RGB", (320, 240), "red") as image:
            image.save(root / name)
        meta = client.get(BASE + "/info", params={"path": name}).json()
        assert meta["kind"] == "image" and meta["can_preview"]
        response = client.get(BASE + "/preview", params={"path": name})
        assert response.headers["content-type"] == "image/jpeg"
        with Image.open(BytesIO(response.content)) as rendered:
            assert rendered.size == (320, 240)
    assert client.get(BASE + "/list", params={"kind": "image"}).json()["total"] == 5


def test_supplement_document_preview_requires_frozen_version_and_matches_hash(formal):
    flow, project_id = formal
    label = "02设计方案/资料.pdf"
    add_file(flow.client, project_id, label, pdf())
    data = pdf("blue")
    batch = upload(flow, project_id, {label: data})
    batch_id = int(batch.rsplit("/", 1)[-1])
    conflict, = flow.call("one", "GET", batch + "/operation").json()["conflicts"]
    base = f"/api/review/{batch_id}"
    url = f"{base}/supplement-files/{conflict['id']}/preview"
    assert flow.call("other", "GET", url).status_code == 403
    assert_pdf(flow.call("one", "GET", url), data)
    body = {"params": {"files": [{"id": conflict["id"], "choice": "replace"}]}}
    assert flow.call("one", "PUT", batch + "/operation", body).status_code == 200
    assert flow.call("one", "POST", batch + "/confirm").status_code == 200
    response = flow.call("one", "POST", batch + "/submit", {})
    assert response.status_code == 200, response.text
    version = flow.call("first", "GET", base).json()["review"]["batch"]["review_snapshot_hash"]
    assert flow.call("first", "GET", url + "?version=stale").status_code == 409
    url += f"?version={version}"
    assert_pdf(flow.call("first", "GET", url), data)
    config = flow.client.app.state.auth.config
    with flow.client.app.state.database.session() as session:
        temp = session.get(Batch, batch_id).temp_path
    target = config.paths.dev_nas_dir / create_paths(config).join(Region.TEMP, temp, label)
    target.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    assert flow.call("first", "GET", url).json()["code"] == "content_changed"
    target.write_bytes(data)
    disable(flow.client, "workbench.business_access")
    assert flow.call("first", "GET", url).json()["code"] == "feature_disabled"
