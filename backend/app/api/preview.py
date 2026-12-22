"""正式资产、实时目录及审核材料共用的预览响应。"""
from fastapi import Response

from app.services.catalog.media import NO_CACHE
from app.services.file_preview import Preview

PREVIEW_RESPONSES = {200: {"content": {"image/jpeg": {}, "application/pdf": {}}}}


def preview_response(content: Preview, headers: dict[str, str] | None = None) -> Response:
    result = {**NO_CACHE, **(headers or {})}
    if content.media_type == "application/pdf":
        result.update({"Content-Disposition": 'inline; filename="preview.pdf"',
                       "Content-Security-Policy": "frame-ancestors 'self'",
                       "Referrer-Policy": "no-referrer"})
    return Response(content.data, media_type=content.media_type, headers=result)
