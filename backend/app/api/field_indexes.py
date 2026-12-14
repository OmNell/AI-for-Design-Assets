"""管理员显式建立字段索引，旧库升级不触发付费请求。"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host, require_login_context
from app.services.auth.service import LoginContext
from app.services.search.field_index_jobs import BuildFields, FieldStatus

router = APIRouter(prefix="/api/admin/field-indexes", route_class=ActionRoute)
Login = Annotated[LoginContext, Depends(require_login_context)]


@router.get("", response_model=FieldStatus)
def status(request: Request, login: Login) -> FieldStatus:
    return request.app.state.field_indexes.read(login)


@router.post("", response_model=FieldStatus, status_code=202, dependencies=[track("建立字段索引", "vector_index")])
def build(body: BuildFields, request: Request, login: Login) -> FieldStatus:
    return request.app.state.field_indexes.build(body, login, client_host(request))


@router.post("/{generation}/{action}", response_model=FieldStatus,
             dependencies=[track("管理字段索引", "vector_index", "generation")])
def action(generation: int, action: Literal["pause", "resume", "retry", "cancel", "switch", "disable", "rollback"],
           request: Request, login: Login) -> FieldStatus:
    return request.app.state.field_indexes.action(generation, action, login, client_host(request))
