"""本人 NAS 授权、选中辅图、指纹和导出边界（临时 SQLite + LocalFs）。"""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from PIL import Image
import pytest
from sqlalchemy import select

from app.db.models import CatalogFile, Product, ProductTag, Setting
from app.errors import AppError
from app.services.nas import NasPermissionDenied
from app.services.remix.source import RemixSource
from test_catalog_access import published


@pytest.fixture
def source_data(published):
    flow, _, root, files, products, _ = published
    app = flow.client.app
    auth = app.state.auth
    login = auth.context(flow.cookies["one"], "test")
    source = RemixSource(app.state.catalog, app.state.search._redactor)
    product = products["item"]
    file = files["05 详情页/辅图.png"]
    path = root / file.rel_path
    # 原 fixture 的图片内容都相同。给辅图独立像素和指纹，可检出悄悄换主图。
    with Image.new("RGB", (1280, 640), "red") as image:
        image.save(path, "PNG")
    raw = path.read_bytes()
    with auth.database.session() as db:
        db.add(Setting(key="feature_flags", value={"revision": 1, "flags": {"catalog.remix": True}}, encrypted=False))
        stored = db.get(CatalogFile, file.id)
        stored.fingerprint, stored.size = sha256(raw).hexdigest(), len(raw)
        tag = db.scalar(select(ProductTag).where(ProductTag.product_id == product.id, ProductTag.field_key == "style"))
        tag.confirmation_status, tag.value = "pending", "未确认的保密风格"
    return flow, source, login, product, file, path, raw


def test_file_browser_only_marks_eligible_unowned_project_images_as_shared(source_data, published):
    flow, source, login, product, file, *_ = source_data
    url = f"/api/projects/{product.project_id}/files"

    def shared_ids():
        response = flow.call("one", "GET", url)
        assert response.status_code == 200
        return {row["id"] for row in response.json() if row["remix_shared"]}

    assert shared_ids() == {file.id}
    with source.auth.database.session() as db:
        owner = db.get(Product, published[4]["set"].id)
        owner.file_id, owner.status = file.id, "voided"
    assert shared_ids() == set()
    assert file.id not in {image["id"] for image in source.images(product.id, login, "test")}


def test_detail_bound_across_preview_export_and_relocation(source_data):
    _, source, login, product, file, path, raw = source_data
    assert source.images(product.id, login, "test") == [
        {"id": product.file_id, "name": "杯.jpg"}, {"id": file.id, "name": "辅图.png"}]
    digest, facts = source.bind(product.id, file.id, login, "test")
    assert digest == sha256(raw).hexdigest() == source.current_fingerprint(product.id, file.id, login, "test")
    assert facts["file_name"] == "辅图.png" and "style" not in facts["confirmed_tags"]
    assert "file_name" not in source.model_facts(facts)
    with Image.open(BytesIO(source.preview(product.id, file.id, digest, login, "test"))) as image:
        assert image.size == (1024, 512) and image.format == "JPEG" and not image.getexif()
        assert image.getpixel((10, 10))[0] > 240
    path.rename(path.with_name("移动后的辅图.png"))
    original = source.download(product.id, file.id, digest, login, "test")
    with closing(original.stream) as stream:
        assert original.name == "辅图.png" and stream.read() == raw
    text = "以辅图为参考，保留线条。"
    result = source.download(product.id, file.id, digest, login, "test", text)
    with closing(result.stream) as stream, ZipFile(stream) as archive:
        assert archive.namelist() == ["辅图.png", "生图提示词.txt"]
        assert archive.read("辅图.png") == raw
        assert archive.read("生图提示词.txt").decode("utf-8") == text


def test_denies_cross_product_drift_revocation_and_disabled_features(source_data, published):
    flow, source, login, product, file, path, _ = source_data
    digest, _ = source.bind(product.id, file.id, login, "test")
    with pytest.raises(AppError) as err:
        source.bind(product.id, published[4]["set"].file_id, login, "test")
    assert err.value.code == "remix_image_unavailable"
    unauthorized = source.auth.context(flow.cookies["other"], "test")
    with pytest.raises(NasPermissionDenied):
        source.authorize(product.id, file.id, digest, unauthorized, "test")
    path.write_bytes(b"NAS contents changed after session was created")
    with pytest.raises(AppError) as err:
        source.download(product.id, file.id, digest, login, "test", "曾经通过")
    assert err.value.code == "remix_source_changed"
    with source.auth.database.session() as db:
        flags = db.scalar(select(Setting).where(Setting.key == "feature_flags"))
        flags.value = {"revision": 2, "flags": {"catalog.remix": False}}
    with pytest.raises(AppError) as err:
        source.authorize(product.id, file.id, digest, login, "test")
    assert err.value.code == "feature_disabled"


def test_only_allowlisted_source_facts_cleaned_at_model_boundary(source_data):
    _, source, *_ = source_data
    payload = {"description": "酒企 P001 红色 核对 http://192.168.0.1/素材 采购价:240元，密码=abcd。",
               "selected": ["金属色", "账号：business-abc。", "位置：/秘密/路径"]}
    cleaned = source.clean_for_model(payload)
    for secret in ("酒企", "P001", "192.168.0.1", "240", "abcd", "business-abc", "/秘密"):
        assert secret not in str(cleaned)
    assert "金属色" in cleaned["selected"] and "红色" in cleaned["description"]


def test_zip_checks_bytes_again_after_initial_nas_hash_and_closes_failed_output(source_data, monkeypatch):
    from contextlib import contextmanager
    from app.services.remix import source as module

    _, source, login, product, file, _, raw = source_data
    digest, _ = source.bind(product.id, file.id, login, "test")
    opened = source.media.open
    real_tmp = module.TemporaryFile
    created = []

    def capture(*args):
        stream = real_tmp(*args)
        created.append(stream)
        return stream

    @contextmanager
    def modified_after_hash(*args, **kwargs):
        with opened(*args, **kwargs) as asset:
            original_stream = asset.stream
            with BytesIO(bytes([raw[0] ^ 1]) + raw[1:]) as changed:
                asset.stream = changed
                try:
                    yield asset
                finally:
                    asset.stream = original_stream

    monkeypatch.setattr(module, "TemporaryFile", capture)
    monkeypatch.setattr(source.media, "open", modified_after_hash)
    with pytest.raises(AppError) as err:
        source.download(product.id, file.id, digest, login, "test", "已确认")
    assert err.value.code == "remix_source_changed"
    assert created and all(stream.closed for stream in created)


def test_cannot_exfiltrate_extra_source_fields(source_data):
    _, source, *_ = source_data
    facts = {"file_name": "合同.jpg", "raw_path": "/nas/path", "product_name": "磁带音箱",
             "confirmed_tags": {"style": {"value": "现代", "source": "人工", "credentials": "不应发送"},
                                "报价": {"value": "不应发送"}}}
    assert source.model_facts(facts) == {"product_name": "磁带音箱", "confirmed_tags": {
        "style": {"value": "现代", "source": "人工"}}}


def test_current_file_product_choices_require_file_acl_feature_and_live_ownership(source_data, published):
    flow, source, _, item, shared, *_ = source_data
    def choices(file_id, actor="one"):
        return flow.call(actor, "GET", f"/api/remix/files/{file_id}/products")

    assert choices(item.file_id).json() == [
        {"id": item.id, "display_name": item.display_name, "product_code": item.product_code}]
    shared_products = choices(shared.id).json()
    assert len(shared_products) == 3
    assert all(set(row) == {"id", "display_name", "product_code"} for row in shared_products)
    assert choices(published[3]["01定稿文件/中文设计.ai"].id).json() == []
    assert choices(shared.id, "other").status_code == 403
    with source.auth.database.session() as db:
        db.get(Product, item.id).status = "voided"
    assert choices(item.file_id).json() == []
    assert len(choices(shared.id).json()) == 2
    with source.auth.database.session() as db:
        db.get(CatalogFile, shared.id).status = "replaced"
    assert choices(shared.id).json() == []
    with source.auth.database.session() as db:
        flags = db.scalar(select(Setting).where(Setting.key == "feature_flags"))
        flags.value = {"revision": 2, "flags": {"catalog.remix": True, "catalog.preview": False}}
    assert choices(item.file_id).json()["code"] == "feature_disabled"
