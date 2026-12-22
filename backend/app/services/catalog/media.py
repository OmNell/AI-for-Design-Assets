"""单文件流、Range 与预览授权。"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from functools import lru_cache
from io import BytesIO
from itertools import batched
from pathlib import Path
import re
import secrets
from typing import BinaryIO, Iterator, Literal
from urllib.parse import quote, urlencode

from PIL import Image, ImageDraw
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import AccessLog, CatalogFile, IngestPlan, Product, Project, User, utcnow
from app.errors import AppError
from app.schemas.catalog import DownloadItem, DownloadProgress, FileCheck
from app.services.auth.service import AuthService, LoginContext
from app.services.document_preview import MAX_DOCUMENT_BYTES, is_document
from app.services.file_preview import Preview, can_preview, preview_material
from app.services.nas import NasNotFound, NasPermissionDenied, NasSessionExpired, NasUnavailable, Region
from app.services.oplog import OplogService
from app.services.thumbs.images import (IMAGE_SUFFIXES, PREVIEW_MAX_BYTES, ImageDecodeError, VARIANT_SIZES, cached_variant,
                                        is_preview_image, render_preview, render_variants)
from app.services.upload.service import UploadService
from .locator import AssetLocator, CHUNK_SIZE, ReadAsset, reference

NO_CACHE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
LARGE_PREVIEW_BYTES = 16 * 1024 * 1024


@lru_cache(maxsize=len(VARIANT_SIZES))
def thumbnail_placeholder(size: int) -> bytes:
    image = Image.new("RGB", (size, size), "#f1f5f9")
    drawing = ImageDraw.Draw(image)
    left, top, right, bottom = size // 4, size // 3, size * 3 // 4, size * 2 // 3
    drawing.rectangle((left, top, right, bottom), outline="#94a3b8", width=max(1, size // 100))
    drawing.line(((left, bottom), (size // 2, top + size // 12), (right, bottom)),
                 fill="#94a3b8", width=max(1, size // 100))
    output = BytesIO()
    image.save(output, "JPEG")
    return output.getvalue()


def is_image(name: str) -> bool:
    return name.lower().endswith(IMAGE_SUFFIXES)


class RangeError(AppError):
    def __init__(self, size: int) -> None:
        super().__init__("invalid_range", "下载范围无效", 416)
        self.size = size


def parse_range(value: str | None, size: int) -> tuple[int, int] | None:
    if value is None:
        return None
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value.strip(), re.IGNORECASE)
    if not match or size == 0 or not (match[1] or match[2]):
        raise RangeError(size)
    if not match[1]:
        count = int(match[2])
        if count == 0:
            raise RangeError(size)
        return max(0, size - count), size - 1
    start = int(match[1])
    end = min(int(match[2]), size - 1) if match[2] else size - 1
    if start >= size or end < start:
        raise RangeError(size)
    return start, end


def file_headers(name: str, size: int, mtime: float, span: tuple[int, int] | None, *, inline: bool) -> dict[str, str]:
    fallback = re.sub(r"[^A-Za-z0-9_.-]", "_", name) or "file"
    length = size if span is None else span[1] - span[0] + 1
    disposition = "inline" if inline else "attachment"
    headers = {**NO_CACHE, "Accept-Ranges": "bytes", "Content-Length": str(length),
               "Last-Modified": format_datetime(datetime.fromtimestamp(int(mtime), timezone.utc), usegmt=True),
               "Content-Disposition": f"{disposition}; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"}
    if span:
        headers["Content-Range"] = f"bytes {span[0]}-{span[1]}/{size}"
    return headers


def stream_headers(asset: ReadAsset, span: tuple[int, int] | None, *, inline: bool) -> dict[str, str]:
    headers = file_headers(asset.name, asset.size, asset.mtime, span, inline=inline)
    headers["ETag"] = f'"{asset.digest}"'
    if asset.warning:
        headers["X-Asset-Warning"] = "content_changed"
    if asset.status in ("voided", "replaced"):
        headers["X-Asset-State"] = asset.status
    return headers


def transfer_chunks(asset: ReadAsset, length: int) -> Iterator[bytes]:
    yield from read_chunks(asset.stream, length)


def read_chunks(stream: BinaryIO, length: int) -> Iterator[bytes]:
    remaining = length
    while remaining:
        chunk = stream.read(min(remaining, CHUNK_SIZE))
        if not chunk:
            raise NasUnavailable("NAS 文件流提前结束")
        remaining -= len(chunk)
        yield chunk


class MediaService:
    def __init__(self, auth: AuthService, locator: AssetLocator) -> None:
        self.auth, self.locator = auth, locator
        self.cache = auth.config.paths.data_dir / "thumbs"

    def _check_login(self, session: Session, login: LoginContext) -> None:
        UploadService._check_login(session, login)
        actor = session.get(User, login.user.id)
        if actor is None or not actor.enabled:
            raise AppError("login_required", "账号已停用，请重新登录", 401)

    @contextmanager
    def open(self, file_id: int, login: LoginContext, host: str, *, feature: str | None = None,
             bundle: bool = False) -> Iterator[ReadAsset]:
        with self.auth.lock, self.auth.database.session() as session:
            self._check_login(session, login)
            # 整包按登记清单读取，不为每个成员重新装载整项目或扫描其他目录。
            ref = reference(session, file_id, for_relocation=not bundle)
            max_bytes = None
            if feature == "catalog.preview" and not is_image(ref.file.rel_path):
                self.auth.features.require(session, feature, business=True)
                if is_document(ref.file.rel_path):
                    max_bytes = MAX_DOCUMENT_BYTES
                elif is_preview_image(ref.file.rel_path):
                    max_bytes = PREVIEW_MAX_BYTES
            fs = self.auth.pool.pin(login.session_id)
        asset = None
        try:
            # 全部下载和大文件的指纹校验使用计算队列。小图浏览及网络发送不占用席位。
            queued = bundle or feature == "catalog.download" or ref.file.size >= LARGE_PREVIEW_BYTES
            with self.auth.compute.foreground("下载校验") if queued else nullcontext():
                asset = self.locator.open(fs, ref, login, host, relocate=not bundle, max_bytes=max_bytes)
            with self.auth.lock, self.auth.database.session() as session:
                self._check_login(session, login)
                current = reference(session, file_id, for_relocation=False)
                if current.file.fingerprint != ref.file.fingerprint or current.project.status != ref.project.status:
                    raise AppError("asset_changed", "文件状态已变化，请重试", 409)
                if bundle:
                    if (current.file.status != "active" or current.project.status != "active" or
                            current.file.rel_path != ref.file.rel_path or current.relative != ref.relative or
                            current.project.current_path != ref.project.current_path):
                        raise AppError("asset_changed", "项目内容已更新，请重新下载", 409)
                    self.auth.features.require(session, "catalog.browse", "catalog.download", business=True)
                elif feature:
                    self.auth.features.require(session, feature, business=True)
            yield asset
        finally:
            try:
                if asset is not None:
                    asset.stream.close()
            finally:
                self.auth.pool.unpin(login.session_id)

    def authorize_main_image(self, file_id: int, login: LoginContext) -> None:
        with self.auth.database.session() as session:
            self._check_login(session, login)
            ref = reference(session, file_id)
            if ref.project.status != "active" or ref.file.status != "active":
                raise AppError("file_not_found", "文件不存在", 404)
        fs = self.auth.pool.get(login.session_id)
        with fs.open_read(self.locator.paths.join(Region.FORMAL, ref.project.current_path, ref.relative)) as stream:
            stream.read(1)

    def record(self, login: LoginContext, kind: str, file_id: int, host: str, outcome: str,
               transfer: str | None = None, *, resume: bool = False, track: bool = True) -> None:
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            query = select(AccessLog).where(AccessLog.session_id == login.session_id, AccessLog.kind == kind,
                AccessLog.target_id == file_id)
            logical_id = f"{transfer}.{outcome}" if transfer else secrets.token_urlsafe(16)
            if transfer:
                previous = session.scalar(query.where(AccessLog.logical_id == logical_id))
            elif resume or kind == "preview":
                interval = timedelta(hours=self.auth.config.server.session_hours) if resume else timedelta(minutes=1)
                previous = session.scalar(query.where(AccessLog.ts >= utcnow() - interval, AccessLog.outcome == outcome)
                    .order_by(AccessLog.id.desc()).limit(1))
            else:
                previous = None
            delivery = "sending" if outcome in ("allowed", "warning") else "failed"
            tracked = transfer is not None and kind == "download" and track
            if previous is not None:
                if tracked:
                    previous.delivery, previous.delivery_at = delivery, utcnow()
                return
            session.add(AccessLog(user_id=login.user.id, session_id=login.session_id, kind=kind,
                                  target_id=file_id, logical_id=logical_id, outcome=outcome, client_host=host,
                                  delivery=delivery if tracked else None, delivery_at=utcnow() if tracked else None))
            action = "预览文件" if kind == "preview" else "下载文件"
            OplogService(session).write(login.user.id, ",".join(login.user.roles), action, "file", str(file_id), None,
                                        {"outcome": outcome}, "成功" if outcome == "allowed" else "异常", host)

    @staticmethod
    def _transfer_query(login: LoginContext, file_id: int, transfer: str):
        prefix = transfer + "."
        return select(AccessLog).where(AccessLog.session_id == login.session_id, AccessLog.kind == "download",
            AccessLog.target_id == file_id, func.substr(AccessLog.logical_id, 1, len(prefix)) == prefix)

    def delivery(self, login: LoginContext, file_id: int, transfer: str) -> DownloadProgress:
        with self.auth.database.session() as session:
            self._check_login(session, login)
            latest = session.scalar(self._transfer_query(login, file_id, transfer).order_by(AccessLog.delivery_at.desc(), AccessLog.id.desc()).limit(1))
            if latest is None:
                return DownloadProgress(status="pending")
            explanations = {"nas_permission_denied": "NAS 无权限", "file_missing": "文件已不存在",
                "content_changed": "文件内容已变化，请打开文件页核对警告",
                "nas_session_expired": "NAS 连接已超时，请重新登录", "file_deleted": "文件已物理删除"}
            message = explanations.get(latest.outcome, "下载失败，请重试") if latest.delivery == "failed" else None
            return DownloadProgress(status=latest.delivery or "pending", message=message)

    def delivered(self, login: LoginContext, file_id: int, transfer: str, complete: bool) -> None:
        with self.auth.database.session() as session:
            row = session.scalar(self._transfer_query(login, file_id, transfer).where(
                AccessLog.outcome.in_(("allowed", "warning"))).order_by(AccessLog.id.desc()).limit(1))
            if row is not None:
                row.delivery, row.delivery_at = ("sent" if complete else "interrupted"), utcnow()

    def bundle_delivered(self, session_id: int, file_ids: list[int], transfer: str, complete: bool) -> None:
        # 整包共享交付结果；分段更新，避免大型项目为每个文件再开启一次事务。
        with self.auth.database.session() as session:
            timestamp = utcnow()
            for ids in batched(file_ids, 500):
                session.execute(update(AccessLog).where(
                    AccessLog.session_id == session_id, AccessLog.kind == "download",
                    AccessLog.logical_id == transfer + ".allowed", AccessLog.target_id.in_(ids),
                    AccessLog.delivery == "sending"
                ).values(delivery="sent" if complete else "interrupted", delivery_at=timestamp))

    def interrupted(self, login: LoginContext, file_id: int, host: str) -> None:
        with self.auth.database.session() as session:
            OplogService(session).write(login.user.id, ",".join(login.user.roles), "文件传输中断", "file",
                                        str(file_id), None, None, "失败", host)

    def check(self, file_id: int, login: LoginContext, host: str, *, purpose: Literal["download", "preview"] = "download") -> FileCheck:
        with self.open(file_id, login, host, feature=f"catalog.{purpose}") as asset:
            params = {"transfer": secrets.token_urlsafe(16)}
            if asset.warning:
                params["allow_changed"] = "true"
            return FileCheck(id=file_id, name=asset.name, size=asset.size, status=asset.status,
                is_image=is_preview_image(asset.name), can_preview=can_preview(asset.name), warning=asset.warning,
                url=f"/api/files/{file_id}/{purpose}?{urlencode(params)}")

    def many(self, file_ids: list[int], login: LoginContext, host: str) -> list[DownloadItem]:
        items = []
        for file_id in dict.fromkeys(file_ids):
            try:
                info = self.check(file_id, login, host)
                if info.warning:
                    raise AppError("content_changed", info.warning, 409)
                items.append(DownloadItem(file_id=file_id, name=info.name, size=info.size, url=info.url))
            except (AppError, NasNotFound, NasPermissionDenied, NasUnavailable) as error:
                code, message = public_error(error)
                self.record(login, "download", file_id, host, code)
                items.append(DownloadItem(file_id=file_id, code=code, error=message))
        return items

    def thumbnail_directory(self, file_id: int, digest: str) -> Path:
        return self.cache / "catalog" / str(file_id) / digest

    def _official_directory(self, plan: IngestPlan | None, file: CatalogFile, digest: str,
                            product_id: int | None) -> Path | None:
        if not plan or not any(row["id"] == file.id and row["fingerprint"] == digest for row in plan.manifest["files"]):
            return None
        origin = next((row["id"] for row in plan.manifest["products"] if row["file_id"] == file.id
                       and (product_id is None or row["id"] == product_id)), None)
        return self.cache / "product" / str(origin) if origin is not None else None

    def missing_sizes(self, file: CatalogFile, product_id: int, plan: IngestPlan | None) -> tuple[int, ...]:
        directory = self.thumbnail_directory(file.id, file.fingerprint)
        official = self._official_directory(plan, file, file.fingerprint, product_id)
        return tuple(size for size in VARIANT_SIZES
                     if cached_variant(directory, size) is None and (official is None or cached_variant(official, size) is None))

    def _official_thumb(self, asset: ReadAsset, product_id: int | None, size: int) -> bytes | None:
        file = asset.reference.file
        if asset.warning or file.first_batch_id is None:
            return None
        with self.auth.database.session() as session:
            directory = self._official_directory(session.get(IngestPlan, file.first_batch_id), file, asset.digest, product_id)
        return cached_variant(directory, size) if directory is not None else None

    def preview(self, file_id: int, size: int, login: LoginContext, host: str, *,
                product_id: int | None = None, allow_changed: bool = False, transfer: str | None = None) -> tuple[Preview, dict[str, str]]:
        if size not in VARIANT_SIZES:
            raise AppError("invalid_thumbnail_size", "图片尺寸不支持", 422)
        try:
            with self.open(file_id, login, host, feature="catalog.preview") as asset:
                if not can_preview(asset.name) or (product_id is not None and not is_image(asset.name)):
                    raise AppError("preview_unsupported", "该格式请下载后查看", 415)
                if asset.warning and not allow_changed:
                    raise AppError("content_changed", asset.warning, 409)
                if is_image(asset.name):
                    picture = self._image_preview(asset, product_id, size)
                    if picture is None:
                        return Preview(thumbnail_placeholder(size)), {**NO_CACHE, "X-Asset-Thumbnail": "paused"}
                    content = Preview(picture)
                else:
                    content = preview_material(self.auth, login, "catalog", asset.name, asset.stream,
                                               asset.size, size, asset.digest)
                warning = bool(asset.warning)
        except ImageDecodeError:
            self.record(login, "preview", file_id, host, "decode_error", transfer)
            if product_id is not None:
                return Preview(thumbnail_placeholder(size)), {**NO_CACHE, "X-Asset-Thumbnail": "placeholder"}
            raise AppError("image_invalid", "图片无法解码，请下载后查看", 422) from None
        except (AppError, NasNotFound, NasPermissionDenied, NasSessionExpired, NasUnavailable) as error:
            self.record(login, "preview", file_id, host, public_error(error)[0], transfer)
            raise
        self.record(login, "preview", file_id, host, "warning" if warning else "allowed", transfer)
        return content, {**NO_CACHE, **({"X-Asset-Warning": "content_changed"} if warning else {})}

    def _image_preview(self, asset: ReadAsset, product_id: int | None, size: int) -> bytes | None:
        directory = self.thumbnail_directory(asset.reference.file.id, asset.digest)
        picture = cached_variant(directory, size) or self._official_thumb(asset, product_id, size)
        if picture is not None:
            return picture
        with self.auth.database.session() as session:
            paused = "ops.thumbnail_rebuild" in self.auth.features.unavailable(session)
        if paused:
            return None if product_id is not None else render_preview(asset.stream, size)
        missing = tuple(candidate for candidate in VARIANT_SIZES if cached_variant(directory, candidate) is None)
        if missing:
            render_variants(asset.stream, directory, missing)
        picture = cached_variant(directory, size)
        if picture is None:
            raise ImageDecodeError("图片缩略图无法读取")
        return picture

    def main_image_id(self, product_id: int) -> int:
        with self.auth.database.session() as session:
            product = session.get(Product, product_id)
            if product is None or product.status != "active":
                raise AppError("product_not_found", "商品不存在或已作废", 404)
            project = session.get(Project, product.project_id)
            if project is None or project.status != "active":
                raise AppError("product_not_found", "商品不存在或已作废", 404)
            ref = reference(session, product.file_id)
            if ref.project.status != "active" or ref.file.project_id != product.project_id or ref.file.status != "active":
                raise AppError("product_not_found", "商品不存在或已作废", 404)
            return product.file_id


def public_error(error: Exception) -> tuple[str, str]:
    if isinstance(error, AppError):
        return error.code, error.message
    if isinstance(error, NasPermissionDenied):
        return "nas_permission_denied", "NAS 无权限"
    if isinstance(error, NasSessionExpired):
        return "nas_session_expired", "NAS 连接已超时，请重新登录"
    if isinstance(error, NasNotFound):
        return "file_missing", "文件已不存在"
    return "nas_unavailable", "NAS 暂时不可用"
