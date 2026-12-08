"""已登录员工查看使用汇总，导出沿用管理员权限。"""
import csv
from datetime import date, datetime
from io import StringIO
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from app.api.dependencies import client_host
from app.errors import AppError
from app.services.auth.service import COOKIE_NAME, LoginContext
from app.services.usage import read_dashboard, record_activity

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


def dashboard_data(request: Request, selected_date: date | None, days: int) -> Dashboard:
    auth = request.app.state.auth
    excluded = [*auth.config.usage.excluded_usernames, auth.config.nas.system_user]
    with auth.database.session() as session:
        auth.features.require(session, "ops.usage_dashboard", business=True)
        return Dashboard.model_validate(read_dashboard(session, selected_date, days, excluded_usernames=excluded))


@router.get("/dashboard")
def dashboard(request: Request, response: Response, login: Login,
              selected_date: SelectedDay = None, days: Window = 7) -> Dashboard:
    response.headers["Cache-Control"] = "no-store"
    return dashboard_data(request, selected_date, days)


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
    return Response(output.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Cache-Control": "no-store", "Content-Disposition":
                             f'attachment; filename="usage-{report.selected_date}-{days}d.csv"'})
