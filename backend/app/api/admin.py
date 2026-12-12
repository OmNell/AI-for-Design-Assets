"""管理员角色表 API。"""
from fastapi import APIRouter, Depends, Request

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host, require_role
from app.db.models import User
from app.schemas.auth import Role, RoleUpdate, UserResponse
from app.schemas.jobs import JobResponse
from app.services.features.jobs import admin_retryable, job_features

router = APIRouter(prefix="/api/admin", route_class=ActionRoute)


@router.get("/jobs", response_model=list[JobResponse])
def list_jobs(request: Request, actor: User = Depends(require_role(Role.ADMIN))) -> list[JobResponse]:
    queue = request.app.state.jobs
    jobs = queue.list_jobs(actor)
    reasons = queue.pause_reasons(jobs)
    rows = []
    with queue.database.session() as session:
        for job in jobs:
            row = JobResponse.model_validate(job)
            row.pause_reason = reasons.get(job.id)
            if isinstance(job.payload, dict) and type(job.payload.get("batch_id")) is int:
                row.batch_id = job.payload["batch_id"]
            if admin_retryable(session, job):
                row.retry_features = list(job_features(session, job))
            rows.append(row)
    return rows


@router.post("/jobs/{id}/retry", response_model=JobResponse,
             dependencies=[track("重试后台任务", "job", "id")])
def retry_job(id: int, request: Request, actor: User = Depends(require_role(Role.ADMIN))) -> JobResponse:
    return JobResponse.model_validate(request.app.state.jobs.retry(id, actor, client_host(request)))


@router.get("/roles", response_model=list[UserResponse])
def list_roles(request: Request, actor: User = Depends(require_role(Role.ADMIN))) -> list[UserResponse]:
    return [UserResponse.model_validate(user) for user in request.app.state.roles.list_users(actor)]


@router.put("/roles", response_model=UserResponse,
             dependencies=[track("修改账号角色", "settings", exclusive=False)])
def update_roles(body: RoleUpdate, request: Request, actor: User = Depends(require_role(Role.ADMIN))) -> UserResponse:
    return UserResponse.model_validate(request.app.state.roles.update(actor, body, client_host(request)))
