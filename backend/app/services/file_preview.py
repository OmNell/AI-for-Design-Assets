"""各文件入口共用的资料预览。主图缓存和二创仍使用原有格式限制。"""
from __future__ import annotations

import hashlib
from contextlib import nullcontext
from dataclasses import dataclass
from io import BytesIO
from threading import BoundedSemaphore
from typing import BinaryIO, Literal

from app.db.models import User
from app.errors import AppError
from app.services.auth.service import AuthService, LoginContext
from app.services.document_preview import MAX_DOCUMENT_BYTES, is_document, preview_document
from app.services.thumbs.images import PREVIEW_MAX_BYTES, ImageDecodeError, is_preview_image, render_preview
from app.services.upload.service import UploadService

Area = Literal["catalog", "nas", "review"]
_document_slots = BoundedSemaphore(2)


@dataclass(frozen=True)
class Preview:
    data: bytes
    media_type: Literal["image/jpeg", "application/pdf"] = "image/jpeg"


def can_preview(name: str) -> bool:
    return is_preview_image(name) or is_document(name)


def _read(stream: BinaryIO, size: int, sha: str | None) -> bytes:
    """仅在限制内读取完整文件。正式及待审资料还须确认送入预览器的字节和已核验指纹一致。"""
    changed = AppError("content_changed", "NAS 文件内容已变化，请刷新后重试", 409)
    with BytesIO() as output:
        remaining = size
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise changed
            output.write(chunk)
            remaining -= len(chunk)
        if stream.read(1) or (sha is not None and hashlib.sha256(output.getbuffer()).hexdigest() != sha):
            raise changed
        return output.getvalue()


def _authorize(auth: AuthService, login: LoginContext, area: Area, original: bool) -> None:
    if area == "review":
        # 审核服务在预览前后独立检查用户、批次和冻结版本。
        return
    with auth.database.session() as session:
        UploadService._check_login(session, login)
        actor = session.get(User, login.user.id)
        if not actor or not actor.enabled:
            raise AppError("login_required", "账号已停用，请重新登录", 401)
        auth.features.require(session, f"{area}.preview", business=True)
        # 浏览器会收到完整 PDF，不能绕过原件下载开关。Office 仅返回转换后的内容。
        if original and f"{area}.download" in auth.features.unavailable(session):
            raise AppError("feature_disabled", "原始 PDF 预览需开启下载权限", 403, {"feature": f"{area}.download"})


def preview_material(auth: AuthService, login: LoginContext, area: Area, name: str, stream: BinaryIO,
                     size: int, width: int, sha: str | None = None) -> Preview:
    if is_preview_image(name):
        if size > PREVIEW_MAX_BYTES:
            raise AppError("preview_too_large", "图片超过 48 MiB，无法在线预览", 413)
        source = BytesIO(_read(stream, size, sha)) if sha is not None else stream
        try:
            return Preview(render_preview(source, width, material_name=name))
        except ImageDecodeError as error:
            if area == "nas":
                raise AppError("preview_unavailable", str(error), 415) from None
            raise AppError("image_invalid", str(error), 422) from None

    if not is_document(name) or width != 1600:
        raise AppError("preview_unsupported", "此格式或预览尺寸不支持，请下载后查看", 415)
    if size > MAX_DOCUMENT_BYTES:
        raise AppError("preview_too_large", "在线预览仅支持 50 MiB 以内的文档", 413)
    if not _document_slots.acquire(timeout=8):
        raise AppError("preview_busy", "预览繁忙，请稍后重试", 503)
    try:
        original = name.lower().endswith(".pdf")
        with nullcontext() if original else auth.compute.foreground("文档转换"):
            _authorize(auth, login, area, original)
            result = preview_document(name, _read(stream, size, sha))
        _authorize(auth, login, area, original)
        return Preview(result, "application/pdf")
    finally:
        _document_slots.release()
