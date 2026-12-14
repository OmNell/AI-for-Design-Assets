"""登录员工查看汇总和本人的上传，管理员可核查团队明细与敏感操作。"""
import csv
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from io import StringIO
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.dependencies import client_host
from app.db.models import User, UserSession, utcnow
from app.errors import AppError
from app.schemas.usage import MemberFilter, Members, Period, SearchStats, SensitiveEvents, SensitiveFilter, UploadFilter, Uploads
from app.services.auth.service import COOKIE_NAME, LoginContext, is_expired
from app.services.oplog import OplogService
from app.services.usage import CST, read_dashboard, record_activity
from app.services.usage.members import read_members
from app.services.usage.sensitive import read_sensitive
from app.services.usage.uploads import read_uploads

router = APIRouter(prefix="/api/usage")


class DailyUsage(BaseModel):
    date: date
    status: Literal["live", "complete", "partial", "unavailable"]
    active: int | None
    files: int | None
    bytes: int | None
    projects: int | None
    searches: int | None
    new_files: int | None
    extra_files: int | None
    main_files: int | None
    quick: int | None
    semantic: int | None
    zero: int | None
    failed: int | None
    pending: int | None


class Dashboard(BaseModel):
    today: date
    selected_date: date
    timezone: str
    as_of: datetime
    coverage_start: date
    coverage_started_at: datetime
    days: list[DailyUsage]
    can_view_team: bool = False


def workspace_login(request: Request) -> LoginContext:
    return request.app.state.auth.context(request.cookies.get(COOKIE_NAME), client_host(request), require_nas=False)


Login = Annotated[LoginContext, Depends(workspace_login)]
SelectedDay = Annotated[date | None, Query(alias="date")]
Window = Annotated[int, Query(ge=7, le=30)]


@router.post("/activity", status_code=204)
def activity(request: Request, login: Login) -> Response:
    with request.app.state.database.session() as session:
        record_activity(session, login.user.id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


def excluded_accounts(request: Request) -> list[str]:
    config = request.app.state.auth.config
    return [*config.usage.excluded_usernames, config.nas.system_user]


@contextmanager
def record_access(request: Request, login: LoginContext, *, team: bool, write: bool = False) -> Iterator[Session]:
    """身份、功能开关、汇总和列表在同一数据库快照核验。"""
    auth = request.app.state.auth
    with auth.database.session() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
        user = session.get(User, login.user.id)
        token = session.get(UserSession, login.session_id)
        if (not user or not user.enabled or not token or token.user_id != user.id
                or token.revoked_at is not None or is_expired(token.expires_at)):
            raise AppError("session_expired", "登录已失效，请重新登录", 401)
        if team and "admin" not in user.roles:
            raise AppError("forbidden", "仅管理员可查看团队明细和敏感操作", 403)
        auth.features.require(session, "ops.usage_dashboard", business=True)
        yield session


def check_period(response: Response, body: Period) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    if (body.start.year < 2 or body.end > utcnow().astimezone(CST).date()
            or not 0 <= (body.end - body.start).days < 90):
        raise AppError("invalid_usage_range", "请选择截至今天、连续 1 至 90 天的日期范围", 422)


# 含账号、项目或文件名的筛选条件只出现在请求体，不进入地址栏和访问日志。
@router.post("/dashboard/members")
def members(request: Request, response: Response, login: Login, body: MemberFilter) -> Members:
    check_period(response, body)
    with record_access(request, login, team=True) as session:
        return Members.model_validate(read_members(session, **body.model_dump(), excluded_usernames=excluded_accounts(request)))


@router.post("/dashboard/uploads")
def uploads(request: Request, response: Response, login: Login, body: UploadFilter) -> Uploads:
    check_period(response, body)
    team = body.scope == "team"
    if not team and body.user_id not in (None, login.user.id):
        raise AppError("forbidden", "个人明细仅可查询本人的上传", 403)
    with record_access(request, login, team=team) as session:
        return Uploads.model_validate(read_uploads(session, **body.model_dump(exclude={"scope", "user_id"}),
            user_id=body.user_id if team else login.user.id, excluded_usernames=excluded_accounts(request)))


@router.post("/dashboard/sensitive")
def sensitive(request: Request, response: Response, login: Login, body: SensitiveFilter) -> SensitiveEvents:
    check_period(response, body)
    with record_access(request, login, team=True) as session:
        return SensitiveEvents.model_validate(read_sensitive(session, **body.model_dump()))


def dashboard_data(request: Request, selected_date: date | None, days: int) -> Dashboard:
    auth = request.app.state.auth
    excluded = excluded_accounts(request)
    with auth.database.session() as session:
        auth.features.require(session, "ops.usage_dashboard", business=True)
        return Dashboard.model_validate(read_dashboard(session, selected_date, days, excluded_usernames=excluded))


@router.get("/dashboard")
def dashboard(request: Request, response: Response, login: Login,
              selected_date: SelectedDay = None, days: Window = 7) -> Dashboard:
    response.headers["Cache-Control"] = "no-store"
    report = dashboard_data(request, selected_date, days)
    report.can_view_team = "admin" in login.user.roles
    return report


@router.get("/dashboard/export", response_class=Response)
def export(request: Request, login: Login, selected_date: SelectedDay = None, days: Window = 7) -> Response:
    if "admin" not in login.user.roles:
        raise AppError("forbidden", "只有管理员可以导出使用日报", 403)
    report = dashboard_data(request, selected_date, days)
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["北京时间日期", "统计状态", "使用人数", "上传文件数", "上传字节数", "新增入库项目",
                     "新项目上传", "补充上传", "追加主图", "搜索次数", "快速搜索", "智能搜索",
                     "零结果", "失败", "处理中", "数据截至（北京时间）"])
    labels = {"live": "统计中", "complete": "已汇总", "partial": "部分时段", "unavailable": "未采集"}
    for day in report.days:
        writer.writerow([day.date, labels[day.status], day.active, day.files, day.bytes, day.projects,
                         day.new_files, day.extra_files, day.main_files, day.searches, day.quick, day.semantic,
                         day.zero, day.failed, day.pending, report.as_of.isoformat()])
    with record_access(request, login, team=True, write=True) as session:
        OplogService(session).write(login.user.id, ",".join(login.user.roles), "导出使用日报", "usage", None, None,
                                    {"end": report.selected_date.isoformat(), "days": days}, "成功", client_host(request))
    return Response(output.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Cache-Control": "no-store", "Content-Disposition":
                             f'attachment; filename="usage-{report.selected_date}-{days}d.csv"'})


@router.post("/dashboard/search")
def search_statistics(request: Request, response: Response, login: Login, body: Period) -> SearchStats:
    from app.services.usage.search import statistics

    check_period(response, body)
    with record_access(request, login, team=True) as session:
        return SearchStats.model_validate(statistics(session, body, excluded_accounts(request)))
