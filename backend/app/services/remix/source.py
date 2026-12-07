"""二创绑定始终以本人可读取的正式文件为准，模型输入与下载都核对实读字节。"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
import re
from tempfile import TemporaryFile
from typing import BinaryIO
from zipfile import ZIP_STORED, ZipFile

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CatalogFile, Product, ProductTag, Project
from app.errors import AppError
from app.services.ai.field_catalog import FIXED_FIELDS
from app.services.auth.service import LoginContext
from app.services.catalog import CatalogService, SHARED_IMAGE_CATEGORIES, shared_remix_image
from app.services.catalog.locator import ReadAsset, Reference, reference
from app.services.catalog.media import is_image, read_chunks
from app.services.nas import NasNotFound, NasPermissionDenied, Region
from app.services.search import Redactor
from app.services.thumbs.images import ImageDecodeError, render_preview

MODEL_FACT_KEYS = ("product_name", "description", "description_source")
PRIVATE_TEXT = re.compile(
    r"(?:合同|内部价|成本价?|报价|底价|采购价|账号|帐号|账户|口令|用户名|API\s*Key|密码|密钥)\s*[:：=为是]?\s*[^，。；;\n]+"
    r"|(?:^|(?<=\s)|(?<=[：:]))/(?!/)[^\s，。；;]+"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b"
    r"|(?:¥|￥|人民币)\s*[\d,.]+|\d[\d,.]*\s*(?:元|万元)(?:/件)?",
    re.IGNORECASE,
)


def _changed() -> AppError:
    return AppError("remix_source_changed", "所选原图内容已变化，请重新选择图片并确认方案", 409)


def _zip_name(name: str) -> str:
    # 兼容 Windows 解压，丢弃路径以及可伪装成扩展名的控制字符。
    clean = re.sub(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069<>:"|?*]', "_",
                   name.replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    if clean.split(".", 1)[0].upper() in {"CON", "PRN", "AUX", "NUL", *{f"COM{i}" for i in range(1, 10)},
                                          *{f"LPT{i}" for i in range(1, 10)}}:
        clean = "_" + clean
    return clean


@dataclass(frozen=True)
class PreparedFile:
    stream: BinaryIO
    name: str
    size: int
    media_type: str


class RemixSource:
    def __init__(self, catalog: CatalogService, redactor_factory: Callable[[Session], Redactor] | None = None) -> None:
        self.catalog = catalog
        self.auth = catalog.auth
        self.media = catalog.media
        self.redactor_factory = redactor_factory

    @staticmethod
    def model_facts(facts: dict) -> dict:
        allowed = {key: facts[key] for key in MODEL_FACT_KEYS if isinstance(facts.get(key), str)}
        tags = facts.get("confirmed_tags", {})
        allowed["confirmed_tags"] = {
            key: {field: entry[field] for field in ("value", "source") if isinstance(entry.get(field), str)}
            for key, entry in tags.items() if key in FIXED_FIELDS and isinstance(entry, dict)
        }
        return allowed

    def clean_for_model(self, payload):
        """仅对已按业务类型列入白名单的资料使用；任意文件或配置不得作为入参。"""
        if self.redactor_factory is None:
            raise AppError("remix_model_policy_missing", "模型外发脱敏配置未就绪", 503)
        with self.auth.database.session() as session:
            redactor = self.redactor_factory(session)

        def clean(value):
            if isinstance(value, str):
                return redactor.clean(PRIVATE_TEXT.sub("[已省略]", value))
            if isinstance(value, list):
                return [clean(item) for item in value]
            if isinstance(value, dict):
                return {key: clean(item) for key, item in value.items()}
            return value

        return clean(payload)

    def _scope(self, session: Session, login: LoginContext, purpose: str) -> None:
        self.media._check_login(session, login)
        self.auth.features.require(session, "catalog.remix", "catalog.browse", f"catalog.{purpose}", business=True)

    @staticmethod
    def _product(session: Session, product_id: int) -> Product:
        product = session.get(Product, product_id)
        if not product or product.status != "active":
            raise AppError("product_not_found", "商品不存在或已作废", 404)
        return product

    def _binding(self, session: Session, product_id: int, file_id: int, digest: str | None,
                 login: LoginContext, purpose: str) -> tuple[Product, Reference]:
        self._scope(session, login, purpose)
        product = self._product(session, product_id)
        ref = reference(session, file_id, for_relocation=False)
        if (ref.project.id != product.project_id or ref.project.status != "active" or ref.file.status != "active"
                or file_id != product.file_id and (ref.file.category not in SHARED_IMAGE_CATEGORIES or
                    session.scalar(select(Product.id).where(Product.file_id == file_id).limit(1)) is not None)):
            raise AppError("remix_image_unavailable", "该图片未关联到当前商品或项目，或已移出正式库", 409)
        if not is_image(ref.file.rel_path):
            raise AppError("preview_unsupported", "二创支持当前可预览的 JPG 和 PNG 图片", 415)
        if ref.file.fingerprint_kind != "full":
            raise AppError("invalid_fingerprint", "所选图片缺少完整指纹，请联系管理员", 409)
        if digest is not None and ref.file.fingerprint != digest:
            raise _changed()
        return product, ref

    def images(self, product_id: int, login: LoginContext, host: str) -> list[dict]:
        with self.auth.database.session() as session:
            self._scope(session, login, "preview")
            product = self._product(session, product_id)
            project = self.catalog.load_project(session, product.project_id)
        self.catalog.authorize_project(project, login, host, relocate=True)
        with self.auth.database.session() as session:
            self._scope(session, login, "preview")
            product = self._product(session, product_id)
            project = self.catalog._current_project(session, project, login, host)
            query = select(CatalogFile).where(CatalogFile.project_id == product.project_id,
                CatalogFile.status == "active", (CatalogFile.id == product.file_id) |
                shared_remix_image()).order_by(
                     (CatalogFile.id != product.file_id), CatalogFile.rel_path)
            candidates = [row for row in session.scalars(query) if is_image(row.rel_path)]
        result = []
        for row in candidates:
            try:
                self.authorize(product.id, row.id, row.fingerprint, login, host)
            except (NasNotFound, NasPermissionDenied):
                continue
            except AppError as exc:
                if exc.code not in {"file_missing", "file_deleted", "file_not_found", "remix_image_unavailable",
                                    "remix_source_changed", "invalid_fingerprint"}:
                    raise
                continue
            result.append({"id": row.id, "name": PurePosixPath(row.rel_path).name})
        return result

    def file_products(self, file_id: int, login: LoginContext, host: str) -> list[dict]:
        with self.auth.database.session() as session:
            self._scope(session, login, "preview")
            found = session.execute(select(CatalogFile, shared_remix_image()).join(Project)
                .where(CatalogFile.id == file_id, CatalogFile.status == "active", Project.status == "active",
                       CatalogFile.fingerprint_kind == "full")).one_or_none()
            if not found:
                return []
            file, shared = found
            if not is_image(file.rel_path):
                return []
            query = select(Product.id, Product.display_name, Product.product_code).where(
                Product.project_id == file.project_id, Product.status == "active")
            if not shared:
                query = query.where(Product.file_id == file.id)
            products = [dict(row) for row in session.execute(query.order_by(Product.product_code)).mappings()]
            digest = file.fingerprint
        if products:
            # 仅在本人能读取这张图片和项目目录时才返回已登记的商品名称。
            self.authorize(products[0]["id"], file_id, digest, login, host)
        return products

    def authorize(self, product_id: int, file_id: int, digest: str, login: LoginContext, host: str,
                  *, purpose: str = "preview") -> None:
        """轮询与模型任务复核文件 ACL；只有需要重定位时才散列整图。"""
        with self.auth.database.session() as session:
            _, ref = self._binding(session, product_id, file_id, digest, login, purpose)
        fs = self.auth.pool.pin(login.session_id)
        try:
            path = self.media.locator.paths.join(Region.FORMAL, ref.project.current_path, ref.relative)
            try:
                with fs.open_read(path) as stream:
                    stream.read(1)
            except NasNotFound:
                with self.media.open(file_id, login, host, feature=f"catalog.{purpose}") as located:
                    if located.warning or located.digest != digest:
                        raise _changed()
                # 重定位后按最新位置重新核对项目目录和文件访问。
                with self.auth.database.session() as session:
                    _, ref = self._binding(session, product_id, file_id, digest, login, purpose)
            self.catalog.authorize_project(ref.project, login, host)
            with self.auth.database.session() as session:
                _, current = self._binding(session, product_id, file_id, digest, login, purpose)
                if (current.project.current_path, current.relative) != (ref.project.current_path, ref.relative):
                    raise AppError("asset_changed", "原图位置已变化，请重试", 409)
        finally:
            self.auth.pool.unpin(login.session_id)

    @contextmanager
    def _current_image(self, product_id: int, file_id: int, digest: str | None, login: LoginContext,
                       host: str, purpose: str) -> Iterator[ReadAsset]:
        with self.auth.database.session() as session:
            _, ref = self._binding(session, product_id, file_id, digest, login, purpose)
        with self.media.open(file_id, login, host, feature=f"catalog.{purpose}") as asset:
            if asset.warning or asset.digest != ref.file.fingerprint:
                raise _changed()
            yield asset
        self.authorize(product_id, file_id, ref.file.fingerprint, login, host, purpose=purpose)

    def current_fingerprint(self, product_id: int, file_id: int, login: LoginContext, host: str) -> str:
        with self._current_image(product_id, file_id, None, login, host, "preview") as asset:
            return asset.digest

    @staticmethod
    def _copy_verified(asset: ReadAsset, output: BinaryIO) -> None:
        # 以实际落地/装包的字节再次校验，NAS 首次计算 SHA 之后仍可能改写。
        copied = sha256()
        for chunk in read_chunks(asset.stream, asset.size):
            copied.update(chunk)
            output.write(chunk)
        if asset.stream.read(1) or copied.hexdigest() != asset.digest:
            raise _changed()

    @contextmanager
    def _verified(self, product_id: int, file_id: int, digest: str | None, login: LoginContext, host: str,
                  purpose: str) -> Iterator[tuple[BinaryIO, str, str]]:
        with TemporaryFile("w+b") as snapshot:
            with self._current_image(product_id, file_id, digest, login, host, purpose) as asset:
                self._copy_verified(asset, snapshot)
                name, bound = _zip_name(asset.name), asset.digest
            snapshot.seek(0)
            yield snapshot, name, bound

    @staticmethod
    def _preview(stream: BinaryIO) -> bytes:
        try:
            return render_preview(stream, 1024)
        except ImageDecodeError:
            raise AppError("remix_invalid_image", "所选图片损坏、过大或无法预览，请重新选择图片", 422) from None

    def bind(self, product_id: int, file_id: int, login: LoginContext, host: str) -> tuple[str, dict]:
        with self._verified(product_id, file_id, None, login, host, "preview") as (stream, name, digest):
            self._preview(stream)
        with self.auth.database.session() as session:
            product, _ = self._binding(session, product_id, file_id, digest, login, "preview")
            tags = session.scalars(select(ProductTag).where(ProductTag.product_id == product_id,
                ProductTag.confirmation_status == "confirmed_value", ProductTag.field_key.in_(FIXED_FIELDS)))
            return digest, {
                "file_name": name, "product_name": product.display_name,
                "description": product.free_text,
                "description_source": "已入库商品说明（可能来自原款 AI 识别，非所选图观察）",
                "confirmed_tags": {tag.field_key: {"label": FIXED_FIELDS[tag.field_key], "value": tag.value,
                                                   "source": "人工已确认（人工填写）" if tag.source == "manual"
                                                   else "人工已确认"}
                                   for tag in tags if tag.value.strip()},
            }

    def preview(self, product_id: int, file_id: int, digest: str, login: LoginContext, host: str) -> bytes:
        with self._verified(product_id, file_id, digest, login, host, "preview") as (stream, _, _):
            picture = self._preview(stream)
        self.authorize(product_id, file_id, digest, login, host)
        return picture

    def download(self, product_id: int, file_id: int, digest: str, login: LoginContext, host: str,
                 prompt: str | None = None) -> PreparedFile:
        """返回完全校验的匿名临时文件；调用方的响应租约在完成或断开时关闭它。"""
        output = TemporaryFile("w+b")
        try:
            with self._current_image(product_id, file_id, digest, login, host, "download") as asset:
                name = _zip_name(asset.name)
                if prompt is None:
                    self._copy_verified(asset, output)
                    mime = "application/octet-stream"
                else:
                    if not prompt.strip():
                        raise AppError("remix_prompt_missing", "还没有通过检查的提示词", 409)
                    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
                        with archive.open(name, "w", force_zip64=True) as member:
                            self._copy_verified(asset, member)
                        archive.writestr("生图提示词.txt", prompt.encode("utf-8"))
                    name = PurePosixPath(name).stem + "-二创.zip"
                    mime = "application/zip"
            size = output.tell()
            output.seek(0)
            return PreparedFile(output, name, size, mime)
        except BaseException:
            output.close()
            raise
