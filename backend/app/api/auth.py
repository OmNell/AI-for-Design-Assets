"""登录、注销与当前用户路由。"""
from fastapi import APIRouter, Depends, Request, Response

from app.api.dependencies import client_host, require_login
from app.db.models import User
from app.schemas.auth import LoginRequest, MessageResponse, UserResponse
from app.services.auth.service import COOKIE_NAME, UPLOAD_DEVICE_COOKIE, token_hash

router = APIRouter(prefix="/api/auth")


def current_user_response(request: Request, user: User) -> UserResponse:
    return UserResponse.model_validate(user).model_copy(update={
        "can_manage_features": request.app.state.auth.features.owner(user),
        "share_permanent_links": request.app.state.settings.server.share_permanent_links,
    })


@router.post("/login", response_model=UserResponse)
def login(body: LoginRequest, request: Request, response: Response) -> UserResponse:
    user, token, expires = request.app.state.auth.login(body.username, body.password.get_secret_value(), client_host(request))
    response.set_cookie(COOKIE_NAME, token, max_age=request.app.state.settings.server.session_hours * 3600,
                        expires=expires, path="/", httponly=True, secure=request.url.scheme == "https", samesite="lax")
    response.set_cookie(UPLOAD_DEVICE_COOKIE, request.app.state.auth.upload_device(token_hash(token)),
                        path="/api", httponly=True, secure=request.url.scheme == "https", samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return current_user_response(request, user)


@router.get("/me", response_model=UserResponse)
def me(request: Request, response: Response, user: User = Depends(require_login)) -> UserResponse:
    response.headers["Cache-Control"] = "no-store"
    return current_user_response(request, user)


@router.post("/logout", response_model=MessageResponse)
def logout(request: Request, response: Response) -> MessageResponse:
    request.app.state.auth.logout(request.cookies.get(COOKIE_NAME, ""), client_host(request),
                                  request.cookies.get(UPLOAD_DEVICE_COOKIE, ""))
    response.delete_cookie(UPLOAD_DEVICE_COOKIE, path="/api", httponly=True, samesite="strict")
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax")
    return MessageResponse(message="已退出登录")
