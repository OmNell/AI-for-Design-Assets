"""入库后操作草稿和差异预览。"""
from fastapi import APIRouter, Depends, Request

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host, feature_access, require_login_context
from app.schemas.postops import LightKind, OperationBody, OperationResponse, ProjectOperations
from app.schemas.upload import BatchResponse, CreateBatchRequest, PrecheckRequest, PrecheckResponse
from app.services.auth.service import LoginContext

router = APIRouter(prefix="/api", route_class=ActionRoute)


@router.get("/projects/{project_id}/operations", response_model=ProjectOperations)
def operations(project_id: int, request: Request, login: LoginContext = Depends(require_login_context)) -> ProjectOperations:
    feature_access(request, "catalog.browse", business=True)
    return request.app.state.postops.options(project_id, login)


@router.get("/operations/voided-projects", response_model=list[ProjectOperations])
def voided(request: Request, login: LoginContext = Depends(require_login_context)) -> list[ProjectOperations]:
    feature_access(request, "catalog.browse", business=True)
    return request.app.state.postops.voided(login)


@router.post("/projects/{project_id}/ops/supplement/precheck", response_model=PrecheckResponse)
def precheck(project_id: int, body: PrecheckRequest, request: Request,
             login: LoginContext = Depends(require_login_context)) -> PrecheckResponse:
    return request.app.state.postops.precheck(project_id, body, login, client_host(request))


@router.post("/projects/{project_id}/ops/supplement", response_model=BatchResponse,
             dependencies=[track("创建补充入库批次", "project", "project_id")])
def supplement(project_id: int, body: CreateBatchRequest, request: Request,
               login: LoginContext = Depends(require_login_context)) -> BatchResponse:
    return request.app.state.upload.create(body, login, client_host(request), project_id=project_id)


@router.post("/projects/{project_id}/ops/{kind}", response_model=OperationResponse,
             dependencies=[track("创建资产变更申请", "project", "project_id")])
def create(project_id: int, kind: LightKind, body: OperationBody, request: Request,
           login: LoginContext = Depends(require_login_context)) -> OperationResponse:
    return request.app.state.postops.create(project_id, kind, body, login, client_host(request))


@router.get("/batches/{batch_id}/operation", response_model=OperationResponse)
def read(batch_id: int, request: Request, login: LoginContext = Depends(require_login_context)) -> OperationResponse:
    return request.app.state.postops.read(batch_id, login)


@router.put("/batches/{batch_id}/operation", response_model=OperationResponse,
             dependencies=[track("保存资产变更草稿", "batch", "batch_id", exclusive=False)])
def update(batch_id: int, body: OperationBody, request: Request,
           login: LoginContext = Depends(require_login_context)) -> OperationResponse:
    return request.app.state.postops.update(batch_id, body, login, client_host(request))


@router.get("/batches/{batch_id}/operation/preview", response_model=OperationResponse)
def preview(batch_id: int, request: Request, login: LoginContext = Depends(require_login_context)) -> OperationResponse:
    return request.app.state.postops.read(batch_id, login, preview=True)
