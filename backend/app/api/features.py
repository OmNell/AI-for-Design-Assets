"""功能开关管理与工作台可用性。"""
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host, require_login_context
from app.db.models import BackupRecord, Oplog, Setting
from app import __version__
from app.services.auth.service import AuthService, COOKIE_NAME, LoginContext
from app.services.features import KEY
from app.services.features.jobs import DELETION_FEATURES
from app.services.features.impact import BACKUP_TASK_KEYS, backup_task_scope, deletion_scope, impact_counts
from app.services.features.registry import FEATURES
from app.services.maintenance.settings import PUBLICATION_BACKUP_PENDING

router = APIRouter(prefix="/api", route_class=ActionRoute)
Login = Annotated[LoginContext, Depends(require_login_context)]


class FeatureRow(BaseModel):
    key: str
    label: str
    package: int
    impact: str
    enabled: bool
    blocked_by: str | None


class ImpactRow(FeatureRow):
    waiting: int
    running: int
    batches: int


class DeletionImpact(BaseModel):
    batch_no: str
    status: str
    completed_files: int
    remaining_files: int | None


class BackupImpact(BaseModel):
    completed: int = 0
    waiting: int = 0
    running: int = 0
    last_success_at: datetime | None = None
    next_scheduled_at: datetime | None = None
    publication_pending: bool = False
    verified_downloads: int | None = None


class PreviewRow(ImpactRow):
    deletions: list[DeletionImpact] | None = None
    backup: BackupImpact | None = None


class HistoryRow(BaseModel):
    id: int
    ts: datetime
    before: dict
    after: dict


class FeatureSettings(BaseModel):
    revision: int
    updated_at: datetime | None
    version: str
    read_only_recovery: bool
    flags: list[ImpactRow]
    history: list[HistoryRow]


class ProposedChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(strict=True, ge=-1)
    changes: dict[str, StrictBool] = Field(min_length=1, max_length=len(FEATURES))


class SaveChanges(ProposedChanges):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def _rows(session: Session, auth: AuthService, values: dict[str, bool]) -> list[ImpactRow]:
    waiting, running, batches = impact_counts(session)
    return [ImpactRow(**row, waiting=waiting[row["key"]], running=running[row["key"]], batches=batches[row["key"]])
            for row in auth.features.describe(values)]


def _settings(auth: AuthService, session: Session) -> FeatureSettings:
    row, revision, values, damaged = auth.features.state(session)
    logs = session.scalars(select(Oplog).where(Oplog.object_type == "settings", Oplog.object_id == KEY)
                           .order_by(Oplog.id.desc()).limit(30))
    return FeatureSettings(revision=revision, updated_at=row.value.get("updated_at") if row and not damaged else None,
        version=__version__, read_only_recovery=auth.config.recovery.read_only,
        flags=_rows(session, auth, dict.fromkeys(FEATURES, False) if damaged else values),
        history=[HistoryRow(id=log.id, ts=log.ts, before=log.before, after=log.after) for log in logs])


@router.get("/features", response_model=dict[str, str])
def availability(request: Request, response: Response) -> dict[str, str]:
    auth = request.app.state.auth
    auth.context(request.cookies.get(COOKIE_NAME), client_host(request), require_nas=False)
    response.headers["Cache-Control"] = "no-store"
    with auth.database.session() as session:
        blocked = auth.features.unavailable(session)
        if auth.config.recovery.read_only:
            blocked["ops.company_map_edit"] = "recovery_read_only"
        return blocked


@router.get("/admin/feature-flags", response_model=FeatureSettings)
def settings(request: Request, response: Response, login: Login) -> FeatureSettings:
    auth = request.app.state.auth
    response.headers["Cache-Control"] = "no-store"
    with auth.lock, auth.database.session() as session:
        auth.features.require_owner(session, login)
        return _settings(auth, session)


@router.post("/admin/feature-flags/preview", response_model=list[PreviewRow])
def preview(body: ProposedChanges, request: Request, login: Login) -> list[PreviewRow]:
    auth = request.app.state.auth
    with auth.lock, auth.database.session() as session:
        auth.features.require_owner(session, login)
        _, before, after = auth.features.proposed(session, body.revision, body.changes)
        result = []
        for row in _rows(session, auth, after):
            if row.enabled == before.get(row.key, True) and row.blocked_by == auth.features.availability_blocker(before, row.key):
                continue
            item = PreviewRow(**row.model_dump())
            if row.key in DELETION_FEATURES:
                item.deletions = [DeletionImpact(**scope) for scope in deletion_scope(session, row.key)]
            if row.key in BACKUP_TASK_KEYS:
                item.backup = BackupImpact(**backup_task_scope(session, row.key))
                if row.key == "ops.backup_schedule":
                    item.backup.next_scheduled_at = request.app.state.system.next_backup_at()
                if row.key == "ops.backup_on_publication":
                    item.backup.publication_pending = session.scalar(
                        select(Setting.id).where(Setting.key == PUBLICATION_BACKUP_PENDING)) is not None
            if row.key == "ops.backup_download":
                verified = session.scalar(select(func.count()).select_from(BackupRecord)
                                          .where(BackupRecord.verified_at.is_not(None)))
                item.backup = BackupImpact(verified_downloads=verified)
            result.append(item)
        return result


@router.patch("/admin/feature-flags", response_model=FeatureSettings,
             dependencies=[track("更新功能开关", "settings")])
def update(body: SaveChanges, request: Request, login: Login) -> FeatureSettings:
    auth = request.app.state.auth
    with auth.lock, auth.database.session() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        actor = auth.features.require_owner(session, login)
        auth.features.save(session, actor, body.revision, body.changes, body.reason, client_host(request))
        if body.changes.get("ops.backup_on_publication") is True:
            request.app.state.system.flush_publication_backup(session)
        state = _settings(auth, session)
    request.app.state.jobs.wake()
    return state
