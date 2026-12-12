"""送审接口共用受理回执，包含进入业务处理前的认证和格式拒绝记录。"""
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import client_host, require_login, require_login_context
from app.db.models import User
from app.errors import AppError
from app.schemas.postops import OperationBody
from app.schemas.review import ReviewResponse, SubmissionReceipt, SubmissionRequest, SubmitRequest
from app.services.auth.service import LoginContext


class SubmissionRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def audited(request: Request) -> Response:
            try:
                return await handler(request)
            except (AppError, RequestValidationError) as exc:
                if request.method != "POST":
                    raise
                login = getattr(request.state, "submission_login", None)
                # 已认证的业务拒绝及后台执行结果由送审服务记录一次。
                if login is not None and isinstance(exc, AppError):
                    raise
                raw_id = request.path_params.get("id", request.path_params.get("batch_id", ""))
                batch_id = int(raw_id) if raw_id.isascii() and raw_id.isdigit() and len(raw_id) <= 19 else None
                reason = exc if isinstance(exc, AppError) else AppError("validation_error", "送审请求参数不正确", 422)
                await run_in_threadpool(request.app.state.review.submissions.refused, batch_id,
                                        login.user if login else None, client_host(request), reason)
                raise

        return audited


router = APIRouter(prefix="/api", route_class=SubmissionRoute)


def submission_login(request: Request, login: LoginContext = Depends(require_login_context)) -> LoginContext:
    request.state.submission_login = login
    return login


@router.post("/batches/{id}/submit", response_model=ReviewResponse)
def submit(id: int, body: SubmitRequest, request: Request, login: LoginContext = Depends(submission_login),
           idempotency_key: str | None = Header(None, max_length=128)) -> ReviewResponse:
    return request.app.state.review.submit(id, body.note, login, client_host(request), idempotency_key, body.expected_revision)


@router.post("/batches/{id}/submission", response_model=SubmissionReceipt, status_code=202)
def request_submission(id: int, body: SubmissionRequest, request: Request, response: Response,
                       login: LoginContext = Depends(submission_login),
                       idempotency_key: str | None = Header(None, max_length=128)) -> SubmissionReceipt:
    receipt = request.app.state.review.submissions.accept(
        id, body.note, login, client_host(request), body.params, idempotency_key, body.expected_revision)
    response.headers["Cache-Control"] = "no-store"
    if receipt.status not in ("queued", "running"):
        response.status_code = 200
    return receipt


@router.get("/batches/{id}/submission", response_model=SubmissionReceipt | None)
def submission(id: int, request: Request, response: Response, user: User = Depends(require_login)) -> SubmissionReceipt | None:
    response.headers["Cache-Control"] = "no-store"
    return request.app.state.review.submissions.latest(id, user)


@router.post("/batches/{batch_id}/operation/submit", response_model=ReviewResponse, name="submit")
def submit_operation(batch_id: int, body: OperationBody, request: Request,
           key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
           login: LoginContext = Depends(submission_login)) -> ReviewResponse:
    return request.app.state.postops.submit(batch_id, body, login, client_host(request), key=key)
