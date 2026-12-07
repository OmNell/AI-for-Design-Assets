"""记录业务请求的到达与处理结果。只记录声明的动作与对象。"""
from collections.abc import Awaitable, Callable, Iterator

from fastapi import Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app.api.dependencies import client_host, require_login_context
from app.errors import AppError
from app.services.auth.service import LoginContext
from app.services.nas.errors import NasError, NasSessionExpired
from app.services.oplog.requests import ActionReceipts


class TrackedAction:
    def __init__(self, action: str, target: str, key: str | None, exclusive: bool) -> None:
        self.action = action
        self.target = target
        self.key = key
        self.exclusive = exclusive

    def target_id(self, request: Request) -> str | None:
        return str(request.path_params[self.key])[:160] if self.key else None

    def __call__(self, request: Request, login: LoginContext = Depends(require_login_context)) -> Iterator[None]:
        service: ActionReceipts = request.app.state.action_receipts
        scope = f"{login.user.id}:{request.url.path}" if self.exclusive else None
        request.state.action_tracked = True
        receipt = service.start(login.user, client_host(request), self.action, self.target, self.target_id(request), scope)
        try:
            yield
        except AppError as error:
            # 二创冲突回显用户的具体要求，仅在本人业务页展示正文。
            reason = "当前方案需要澄清，请在二创页查看。" if error.code == "remix_plan_conflict" else error.message
            service.finish(receipt, "失败", error.code, reason)
            raise
        except (RequestValidationError, HTTPException):
            service.finish(receipt, "失败", "request_rejected", "请求参数或当前权限未通过检查。")
            raise
        except NasSessionExpired:
            service.finish(receipt, "中断", "nas_session_expired", "当前账号的 NAS 会话已失效，请重新登录。")
            raise
        except NasError:
            service.finish(receipt, "失败", "nas_error", "NAS 操作未完成，请核对连接、权限和目标文件。")
            raise
        except BaseException:
            service.finish(receipt, "待核实", "request_interrupted", "请求未正常结束，请核对业务状态。")
            raise
        else:
            service.finish(receipt, "已处理", reason="请求处理完成，后台任务的执行结果以任务记录为准。")


def track(action: str, target: str, key: str | None = None, *, exclusive: bool = True):
    return Depends(TrackedAction(action, target, key, exclusive))


class ActionRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()
        tracked = next((dep.dependency for dep in self.dependencies if isinstance(dep.dependency, TrackedAction)), None)
        if tracked is None:
            return handler

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except (AppError, RequestValidationError) as error:
                if not getattr(request.state, "action_tracked", False):
                    # 登录失效或 JSON 无法解析时，请求尚未取得核实的操作人身份。
                    reason = error if isinstance(error, AppError) else AppError("validation_error", "请求参数不正确", 422)
                    await run_in_threadpool(request.app.state.action_receipts.refused, tracked.action, tracked.target,
                                            tracked.target_id(request), client_host(request), reason)
                raise

        return handle
