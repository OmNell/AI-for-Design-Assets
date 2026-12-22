"""审核、对照表、目录树与待办路由。"""
from typing import Literal

from fastapi import APIRouter, Depends, Header, Request, Response

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host, feature_access, require_login, require_role
from app.api.dependencies import require_login_context
from app.api.preview import PREVIEW_RESPONSES, preview_response
from app.services.auth.service import LoginContext
from app.services.catalog.media import NO_CACHE
from app.db.models import User
from app.schemas.audit import (AcknowledgeNotices, AuditResponse, CompanyMap, CompanyMapUpdate, NoticeKind, PassRequest, PathRequest,
                               PinsRequest, ProductConfirmationRequest, QueueItem, RejectRequest, TodoItem, TreeRoot)
from app.schemas.auth import Role

router = APIRouter(prefix="/api", route_class=ActionRoute)


@router.get("/company-map", response_model=CompanyMap)
@router.get("/admin/company-map", response_model=CompanyMap, dependencies=[Depends(require_role(Role.ADMIN))])
def company_map(request: Request, response: Response, login: LoginContext = Depends(require_login_context)) -> CompanyMap:
    response.headers.update(NO_CACHE)
    return request.app.state.company_map.read(login)


@router.put("/company-map", response_model=CompanyMap,
            dependencies=[track("保存企业行业对照表", "settings")])
def save_company_map(body: CompanyMapUpdate, request: Request, login: LoginContext = Depends(require_login_context)) -> CompanyMap:
    return request.app.state.company_map.save(login, body, client_host(request))


@router.put("/admin/company-map", response_model=CompanyMap,
            dependencies=[track("保存企业行业对照表", "settings"), Depends(require_role(Role.ADMIN))])
def save_admin_company_map(body: CompanyMapUpdate, request: Request, login: LoginContext = Depends(require_login_context)) -> CompanyMap:
    return request.app.state.company_map.save(login, body, client_host(request), legacy_admin=True)


@router.get("/catalog/tree", response_model=list[TreeRoot])
def catalog_tree(request: Request, user: User = Depends(require_login)) -> list[TreeRoot]:
    feature_access(request, business=True)
    return request.app.state.company_map.tree(user)


@router.get("/todos", response_model=list[TodoItem])
def todos(request: Request, response: Response, user: User = Depends(require_login)) -> list[TodoItem]:
    response.headers.update(NO_CACHE)
    return request.app.state.notify.todos(user)


@router.post("/todos/{key}/acknowledge", status_code=204,
             dependencies=[track("确认待办已阅", "todo", "key", exclusive=False)])
def acknowledge(key: NoticeKind, body: AcknowledgeNotices, request: Request,
                user: User = Depends(require_login)) -> Response:
    request.app.state.notify.acknowledge(user, key, body.tokens, client_host(request))
    return Response(status_code=204)


@router.get("/review/queue", response_model=list[QueueItem])
def queue(stage: Literal["first", "final"], request: Request, user: User = Depends(require_login)) -> list[QueueItem]:
    return request.app.state.audit.queue(stage, user)


@router.get("/review/{batch_id}", response_model=AuditResponse)
def read(batch_id: int, request: Request, user: User = Depends(require_login)) -> AuditResponse:
    return request.app.state.audit.read(batch_id, user)


@router.get("/review/{batch_id}/supplement-files/{file_id}/preview", responses=PREVIEW_RESPONSES)
def supplement_preview(batch_id: int, file_id: int, request: Request, version: str | None = None,
                       login: LoginContext = Depends(require_login_context)) -> Response:
    content = request.app.state.audit.supplement_preview(batch_id, file_id, version, login, client_host(request))
    return preview_response(content)


@router.post("/review/{batch_id}/claim", response_model=AuditResponse,
             dependencies=[track("领取审核", "batch", "batch_id")])
def claim(batch_id: int, request: Request, version: str = Header(alias="X-Review-Version"), user: User = Depends(require_login)) -> AuditResponse:
    return request.app.state.audit.claim(batch_id, user, client_host(request), version)


@router.post("/review/{batch_id}/release", response_model=AuditResponse,
             dependencies=[track("释放审核", "batch", "batch_id")])
def release(batch_id: int, request: Request, version: str = Header(alias="X-Review-Version"), user: User = Depends(require_login)) -> AuditResponse:
    return request.app.state.audit.release(batch_id, user, client_host(request), version)


@router.put("/review/{batch_id}/pins", response_model=AuditResponse,
             dependencies=[track("保存审核钉图意见", "batch", "batch_id", exclusive=False)])
def pins(batch_id: int, body: PinsRequest, request: Request, version: str = Header(alias="X-Review-Version"), user: User = Depends(require_login)) -> AuditResponse:
    return request.app.state.audit.pins(batch_id, body.pins, user, client_host(request), version)


@router.put("/review/{batch_id}/path", response_model=AuditResponse,
             dependencies=[track("设置审核存放位置", "batch", "batch_id", exclusive=False)])
def change_path(batch_id: int, body: PathRequest, request: Request, version: str = Header(alias="X-Review-Version"), user: User = Depends(require_login)) -> AuditResponse:
    return request.app.state.audit.change_path(batch_id, body.won, body.company_id, user, client_host(request), version)


@router.put("/review/{batch_id}/products/{product_id}/confirmation", response_model=AuditResponse,
             dependencies=[track("确认审核主图", "batch", "batch_id", exclusive=False)])
def confirm_product(batch_id: int, product_id: int, body: ProductConfirmationRequest, request: Request,
                    version: str = Header(alias="X-Review-Version"), user: User = Depends(require_login)) -> AuditResponse:
    return request.app.state.audit.confirm_product(batch_id, product_id, body.confirmed, user, client_host(request), version)


@router.post("/review/{batch_id}/pass", response_model=AuditResponse,
             dependencies=[track("审核通过", "batch", "batch_id")])
def approve(batch_id: int, body: PassRequest, request: Request, version: str = Header(alias="X-Review-Version"), login: LoginContext = Depends(require_login_context)) -> AuditResponse:
    return request.app.state.audit.approve(batch_id, body.checklist, login, client_host(request), version, body.confirm)


@router.post("/review/{batch_id}/reject", response_model=AuditResponse,
             dependencies=[track("驳回审核", "batch", "batch_id")])
def reject(batch_id: int, body: RejectRequest, request: Request, version: str = Header(alias="X-Review-Version"), user: User = Depends(require_login)) -> AuditResponse:
    return request.app.state.audit.reject(batch_id, body.comment, body.pins, user, client_host(request), version)
