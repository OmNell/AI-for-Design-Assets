"""登录前可读的独立教学资料。只公开资料包的固定文件，不挂载整个目录。"""
from __future__ import annotations

import stat
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

router = APIRouter(prefix="/help", include_in_schema=False)

_TYPES = {
    "index.html": "text/html",
    "cover.jpg": "image/jpeg",
    **{f"lesson-{i:02}.mp4": "video/mp4" for i in range(7)},
    **{f"{name}.pdf": "application/pdf" for name in (
        "manual", "uploader", "first-review", "final-review", "business", "admin", "checklist",
    )},
}

# 资料包的课程脚本在独立源中运行，无法读取工作台会话、存储或业务接口。
_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-downloads; "
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src 'self' data:; media-src 'self'; connect-src 'none'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
    "X-Content-Type-Options": "nosniff",
}

_MISSING = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>帮助中心 · 设计资产工作台</title>
<style>
body{margin:0;background:#f4f7fb;color:#173250;font:16px/1.7 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:32rem;margin:15vh auto;padding:2rem}h1{font-size:1.55rem}
p{color:#49627c}a{color:#1559b5;text-decoration:none}
a:first-of-type{display:inline-block;padding:.45rem 1rem;margin:1rem 1rem 0 0;color:white;
background:#1e5cca;border-radius:.5rem}
</style></head><body><main>设计资产工作台　/　帮助中心
<h1>教学资料暂未就绪</h1>
<p>请联系管理员安装帮助资料包。安装后刷新本页，即可查看操作手册和视频教学。</p>
<a href="">刷新页面</a><a href="/">返回工作台</a></main></body></html>"""


@router.api_route("", methods=["GET", "HEAD"])
def redirect_help(request: Request) -> RedirectResponse:
    query = request.url.query
    return RedirectResponse("/help/" + ("?" + query if query else ""))


@router.api_route("/{name:path}", methods=["GET", "HEAD"])
def help_file(request: Request, name: str) -> Response:
    filename = name or "index.html"
    if filename not in _TYPES:
        raise HTTPException(404)
    root: Path = request.app.state.help_root
    path = root / filename
    try:
        if root.is_symlink() or root.is_junction():
            raise HTTPException(404)
        info = path.lstat()
    except OSError:
        if not name:
            return HTMLResponse(_MISSING, headers=_PAGE_HEADERS)
        raise HTTPException(404) from None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise HTTPException(404)

    headers = _PAGE_HEADERS if filename == "index.html" else {
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache",
    }
    pdf = filename.endswith(".pdf")
    download = pdf and request.query_params.get("download") == "1"
    return FileResponse(path, media_type=_TYPES[filename], headers=headers, stat_result=info,
                        filename=filename if pdf else None,
                        content_disposition_type="attachment" if download else "inline")
