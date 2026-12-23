"""批次路由仅解析参数、调用服务；内容经有界分片直接传 NAS。"""
from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel
from fastapi.responses import Response

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host, require_role, require_login, require_login_context
from app.db.models import User
from app.schemas.upload import FileCompletion, ThumbnailStates, UploadTurn
from app.schemas.auth import Role
from app.schemas.upload import BatchResponse, BatchSummary, CreateBatchRequest, PrecheckRequest, PrecheckResponse, PreDescriptionInput, PreDescriptionView, ResumeRequest, RetryAiInput, TerminateBatchRequest
from app.services.auth.service import COOKIE_NAME, UPLOAD_DEVICE_COOKIE, LoginContext

router = APIRouter(prefix="/api/batches", route_class=ActionRoute)


def cached_login(request: Request) -> LoginContext:
    return request.app.state.auth.context(request.cookies.get(COOKIE_NAME), client_host(request), require_nas=False)


@router.get("/{id}/thumbs/{batch_file_id}/{size}")
def thumbnail(id: int, batch_file_id: int, size: int, request: Request,
              login: LoginContext = Depends(cached_login)) -> Response:
    data = request.app.state.thumbs.image(id, batch_file_id, size, login)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


class ChunkResponse(BaseModel):
    bytes_received: int
    parallel_files: int | None = None


def upload_user(request: Request, id: int, x_upload_token: str | None = Header(default=None)) -> LoginContext:
    return request.app.state.upload.authorize(id, x_upload_token, request.cookies.get(COOKIE_NAME), client_host(request))


def file_upload_user(request: Request, id: int, x_upload_token: str | None = Header(default=None)) -> LoginContext:
    return request.app.state.upload.authorize_file(id, x_upload_token, request.cookies.get(COOKIE_NAME),
                                                  request.cookies.get(UPLOAD_DEVICE_COOKIE, ""), client_host(request))


@router.post("/precheck", response_model=PrecheckResponse)
def precheck(body: PrecheckRequest, request: Request, user: User = Depends(require_role(Role.UPLOADER)), resume_id: int | None = None) -> PrecheckResponse:
    return request.app.state.upload.checked_preview(body, user, client_host(request), resume_id)


@router.post("", response_model=BatchResponse,
             dependencies=[track("创建入库批次", "upload", exclusive=False)])
def create(body: CreateBatchRequest, request: Request, login: LoginContext = Depends(require_login_context),
           idempotency_key: str | None = Header(None, min_length=1, max_length=128)) -> BatchResponse:
    return request.app.state.upload.create(body, login, client_host(request), creation_key=idempotency_key)


@router.get("", response_model=list[BatchResponse])
def list_batches(request: Request, role: Role | None = None, status: str | None = Query(default=None, min_length=1, max_length=30),
                 user: User = Depends(require_login)) -> list[BatchResponse]:
    return request.app.state.upload.list(user, role, status)


@router.get("/summary", response_model=list[BatchSummary])
def batch_summaries(request: Request, role: Role | None = None,
                    status: str | None = Query(default=None, min_length=1, max_length=30),
                    user: User = Depends(require_login)) -> list[BatchSummary]:
    return request.app.state.upload.summaries(user, role, status)


@router.get("/{id}", response_model=BatchResponse)
def detail(id: int, request: Request, user: User = Depends(require_login)) -> BatchResponse:
    return request.app.state.upload.view(id, user)


@router.post("/{id}/retry-ai", response_model=BatchResponse,
             dependencies=[track("重试整批识别", "batch", "id")])
def retry_ai(id: int, request: Request, body: RetryAiInput | None = None,
             login: LoginContext = Depends(require_login_context)) -> BatchResponse:
    return request.app.state.upload.retry_ai(id, login, client_host(request), body)


@router.get("/{id}/upload-state", response_model=BatchResponse | UploadTurn)
def state(id: int, request: Request, compact: bool = False,
          login: LoginContext = Depends(upload_user)) -> BatchResponse | UploadTurn:
    return request.app.state.upload.state(id, login, client_host(request), compact=compact)


@router.put("/{id}/files/{file_id}/chunks/{index}", response_model=ChunkResponse, response_model_exclude_none=True)
async def chunk(id: int, file_id: int, index: int, request: Request, login: LoginContext = Depends(file_upload_user)) -> ChunkResponse:
    length = request.headers.get("content-length")
    size = int(length) if length and len(length) <= 18 and length.isascii() and length.isdigit() else None
    result = await request.app.state.upload.receive(id, file_id, index, request.stream(), login, client_host(request), size)
    return ChunkResponse(**result)


@router.post("/{id}/files/{file_id}/complete", response_model=FileCompletion | BatchResponse)
def complete(id: int, file_id: int, request: Request, compact: bool = False,
             login: LoginContext = Depends(file_upload_user)) -> FileCompletion | BatchResponse:
    return request.app.state.upload.complete(id, file_id, login, client_host(request), compact=compact)


@router.get("/{id}/thumbnail-status", response_model=ThumbnailStates)
def thumbnail_status(id: int, request: Request, login: LoginContext = Depends(cached_login)) -> ThumbnailStates:
    return request.app.state.upload.thumbnail_status(id, login)


@router.post("/{id}/pause", response_model=BatchResponse)
def pause(id: int, request: Request, login: LoginContext = Depends(upload_user)) -> BatchResponse:
    return request.app.state.upload.pause(id, login, client_host(request))


@router.post("/{id}/cancel", response_model=BatchResponse,
             dependencies=[track("终止批次", "batch", "id")])
def terminate(id: int, body: TerminateBatchRequest, request: Request, login: LoginContext = Depends(require_login_context)) -> BatchResponse:
    return request.app.state.upload.terminate(id, login, body.reason, client_host(request), confirmed=body.confirmed)


@router.get("/{id}/pre-descriptions", response_model=PreDescriptionView)
def pre_descriptions(id: int, request: Request, login: LoginContext = Depends(require_login_context)) -> PreDescriptionView:
    return request.app.state.upload.pre_descriptions(id, login)


@router.put("/{id}/products/{product_id}/pre-description", response_model=PreDescriptionView,
             dependencies=[track("保存商品预描述", "batch", "id", exclusive=False)])
def save_pre_description(id: int, product_id: int, body: PreDescriptionInput, request: Request,
                         login: LoginContext = Depends(require_login_context)) -> PreDescriptionView:
    return request.app.state.upload.save_pre_description(id, product_id, body, login, client_host(request))


@router.post("/{id}/confirm", response_model=BatchResponse,
             dependencies=[track("确认预描述", "batch", "id")])
def confirm(id: int, request: Request, login: LoginContext = Depends(require_login_context)) -> BatchResponse:
    return request.app.state.upload.confirm(id, login, client_host(request))


@router.post("/{id}/resume", response_model=BatchResponse,
             dependencies=[track("恢复上传", "batch", "id")])
def resume(id: int, body: ResumeRequest, request: Request, login: LoginContext = Depends(require_login_context)) -> BatchResponse:
    return request.app.state.upload.resume(id, body, login, client_host(request))
