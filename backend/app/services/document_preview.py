"""调用方先核对文件、版本及访问权限。只接收内容，不向转换器提供 NAS 路径。"""
from __future__ import annotations

import os
from pathlib import Path

from app.errors import AppError

from .office_converter import MAX_DOCUMENT_BYTES, OFFICE, ConversionError, convert, request_pdf


def is_document(name: str) -> bool:
    ext = Path(name).suffix.lower()
    return ext == ".pdf" or ext in OFFICE


def preview_document(name: str, content: bytes) -> bytes:
    if len(content) > MAX_DOCUMENT_BYTES:
        raise AppError("preview_too_large", "在线预览仅支持 50 MiB 以内的文档", 413)
    ext = Path(name).suffix.lower()
    if ext == ".pdf" and content.startswith(b"%PDF-"):
        return content
    if ext not in OFFICE:
        raise AppError("preview_unsupported", "文档内容或格式不支持预览，请下载后查看", 415)

    try:
        address = os.environ.get("NASWB_OFFICE_SOCKET")
        return request_pdf(address, ext, content) if address else convert(ext, content)
    except ConversionError as exc:
        if exc.reason == "timeout":
            raise AppError("preview_timeout", "文档转换超时，请稍后重试或下载后查看", 504) from None
        if exc.reason == "invalid":
            raise AppError("preview_invalid", "文档已加密、损坏或无法转换，请下载后查看", 422) from None
        if exc.reason == "oversize":
            raise AppError("preview_too_large", "文档展开或转换后过大，请下载后查看", 413) from None
        raise AppError("preview_unavailable", "服务器未启用 Office 预览或转换服务不可用，请联系管理员", 503) from None
