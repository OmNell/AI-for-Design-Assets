"""本人二创会话；所有写请求沿用同源保护。"""
from contextlib import ExitStack
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from app.api.action_tracking import ActionRoute, track
from app.schemas.remix import Create, Detail, Edit, ImageChoice, Message, ProductChoice, Result, RunView, Summary, Versioned

from app.api.catalog import AssetResponse
from app.db.models import RemixRun
from app.errors import AppError
from app.api.dependencies import client_host, feature_access, require_login_context
from app.services.auth.service import LoginContext
from app.services.remix.service import FEATURE, conflict, run_view

def no_cache(response: Response) -> None:
    response.headers.update(CACHE)


router = APIRouter(prefix="/api/remix", route_class=ActionRoute, dependencies=[Depends(no_cache)])
Login = Annotated[LoginContext, Depends(require_login_context)]
CACHE = {"Cache-Control": "private, no-store"}


@router.get("/products/{product_id}/images", response_model=list[ImageChoice])
def images(product_id: int, request: Request, login: Login):
    feature_access(request, FEATURE, business=True)
    return request.app.state.remix.source.images(product_id, login, client_host(request))


@router.get("/files/{file_id}/products", response_model=list[ProductChoice])
def file_products(file_id: int, request: Request, login: Login):
    return request.app.state.remix.source.file_products(file_id, login, client_host(request))


@router.post("/sessions", response_model=Detail,
    dependencies=[track("创建二创方向", "remix_session", exclusive=False)])
def create(body: Create, request: Request, login: Login):
    return request.app.state.remix.create(login, client_host(request), body.product_id, body.file_id, body.request_id)


@router.get("/sessions", response_model=list[Summary])
def sessions(product_id: int, file_id: int, request: Request, login: Login):
    return request.app.state.remix.list(login, client_host(request), product_id, file_id)


@router.get("/sessions/{sid}", response_model=Detail)
def detail(sid: int, request: Request, login: Login):
    return request.app.state.remix.detail(sid, login, client_host(request))


@router.post("/sessions/{sid}/messages", response_model=Detail,
    dependencies=[track("发送二创对话", "remix_session", "sid", exclusive=False)])
def message(sid: int, body: Message, request: Request, login: Login):
    return request.app.state.remix.message(sid, login, client_host(request), body.request_id, body.expected_revision, body.text)


@router.patch("/sessions/{sid}/plan", response_model=Detail,
    dependencies=[track("保存二创方案", "remix_session", "sid", exclusive=False)])
def plan(sid: int, body: Edit, request: Request, login: Login):
    return request.app.state.remix.change(sid, login, client_host(request), "plan", body.request_id, body.expected_revision, body.changes)


@router.post("/sessions/{sid}/confirm", response_model=Detail,
    dependencies=[track("确认二创方案", "remix_session", "sid", exclusive=False)])
def confirm(sid: int, body: Versioned, request: Request, login: Login):
    return request.app.state.remix.change(sid, login, client_host(request), "confirm", body.request_id, body.expected_revision)


@router.post("/sessions/{sid}/runs", response_model=Detail,
    dependencies=[track("申请生成提示词", "remix_session", "sid", exclusive=False)])
def generate(sid: int, body: Versioned, request: Request, login: Login):
    return request.app.state.remix.change(sid, login, client_host(request), "runs", body.request_id, body.expected_revision)


@router.get("/sessions/{sid}/runs/{rid}", response_model=RunView)
def run(sid: int, rid: int, request: Request, login: Login):
    svc = request.app.state.remix
    svc.authorized(sid, login, client_host(request))
    with svc.db.session() as db:
        item = db.get(RemixRun, rid)
        if not item or item.session_id != sid:
            raise AppError("remix_run_missing", "生成任务不存在", 404)
        return run_view(item)


@router.get("/sessions/{sid}/result", response_model=Result)
def result(sid: int, request: Request, login: Login):
    return request.app.state.remix.result(sid, login, client_host(request), verify_content=True)


@router.get("/sessions/{sid}/preview")
def preview(sid: int, request: Request, login: Login):
    svc, host = request.app.state.remix, client_host(request)
    room = svc.authorized(sid, login, host)
    return Response(svc.source.preview(room.product_id, room.file_id, room.fingerprint, login, host),
                    media_type="image/jpeg", headers=CACHE)


def deliver(sid: int, request: Request, login: Login, *, bundle: bool):
    svc, host = request.app.state.remix, client_host(request)
    room = svc.authorized(sid, login, host)
    approved = svc.result(sid, login, host) if bundle else None
    with ExitStack() as lease:
        prepared = svc.source.download(room.product_id, room.file_id, room.fingerprint, login, host,
                                       prompt=approved["prompt"] if approved else None)
        lease.callback(prepared.stream.close)
        if approved and svc.result(sid, login, host) != approved:
            raise conflict("方案在打包期间已变化，请重新导出")
        with svc.db.session() as db:
            svc.access(db, login)
            svc.auth.features.require(db, "catalog.download")
            svc.log(db, login, host, "导出二创包" if bundle else "下载二创原图", sid)
        headers = {**CACHE, "Content-Disposition": "attachment; filename*=UTF-8''" + quote(prepared.name, safe=""),
                   "Content-Length": str(prepared.size), "X-Content-Type-Options": "nosniff"}
        chunks = iter(lambda: prepared.stream.read(256 * 1024), b"")
        return AssetResponse(chunks, lease.pop_all(), headers=headers, media_type=prepared.media_type)


@router.get("/sessions/{sid}/original")
def original(sid: int, request: Request, login: Login):
    return deliver(sid, request, login, bundle=False)


@router.get("/sessions/{sid}/export")
def export(sid: int, request: Request, login: Login):
    return deliver(sid, request, login, bundle=True)
