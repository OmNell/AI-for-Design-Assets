"""首页批次摘要：批次进度与正式库的当前资产状态分别读取。"""
from __future__ import annotations

from datetime import timezone

from sqlalchemy import ColumnElement, Select, case, func, select
from sqlalchemy.orm import Session

from app.db.models import Batch, CatalogFile, Product, Project, User
from app.schemas.upload import BatchSummary


COMPLETED = {"ingest": "入库完成", "supplement": "补充完成", "rename": "改名完成", "move": "移动完成",
             "retag": "标签修改完成", "archive_repair": "档案修复完成"}
LIFECYCLE_OPERATIONS = {"void": "作废", "restore": "恢复", "purge": "物理删除"}


def _display_status(kind: str, status: str, operation: dict[str, object]) -> str:
    if status != "已入库":
        if kind != "ingest":
            return {"入库中": "执行中", "入库异常": "执行异常"}.get(status, status)
        return status
    if kind not in LIFECYCLE_OPERATIONS:
        return COMPLETED.get(kind, "操作完成")
    if operation.get("project"):
        target = "项目"
    else:
        targets = [label for key, label in (("product_ids", "商品"), ("file_ids", "文件")) if operation.get(key)]
        target = "所选" + "和".join(targets) if targets else "资产"
    action = "作废并物理删除" if kind == "void" and operation.get("immediate_delete") else LIFECYCLE_OPERATIONS[kind]
    return target + action + "完成"


def _asset_status(project_status: str | None, previously_voided: bool, has_voided: bool | None, has_deleted: bool | None) -> str | None:
    if project_status == "deleted":
        return "项目已物理删除"
    if project_status == "voided":
        return "项目已作废，部分资产已物理删除" if has_deleted else "项目已作废"
    if project_status != "active":
        return None
    notices = []
    if previously_voided:
        notices.append("项目已恢复")
    if has_voided:
        notices.append("部分资产已作废")
    if has_deleted:
        notices.append("部分资产已物理删除")
    return "，".join(notices) or None


def batch_summaries(session: Session, scope: ColumnElement[bool]) -> list[BatchSummary]:
    visible_projects = select(Batch.project_id).where(scope, Batch.project_id.is_not(None)).distinct()

    def inactive_assets(model: type[Product] | type[CatalogFile]) -> Select[tuple[int, str]]:
        return select(model.project_id, model.status).where(model.project_id.in_(visible_projects),
                                                            model.status.in_(("voided", "deleted")))

    inactive = inactive_assets(Product).union(inactive_assets(CatalogFile)).subquery()
    flags = select(inactive.c.project_id, func.max(inactive.c.status == "voided").label("has_voided"),
                   func.max(inactive.c.status == "deleted").label("has_deleted")).group_by(inactive.c.project_id).subquery()
    # 在一个 SQLite 读快照中读取已发布状态；无需载入批次文件、主图、AI 标签或历史版本。
    query = (select(Batch.id, Batch.batch_no, Batch.kind, Batch.status, Batch.updated_at, Batch.owner_id,
                    func.coalesce(User.display_name, User.username).label("owner_name"),
                    Batch.payload["folder_name"].as_string().label("folder_name"),
                    Batch.payload["queued"].as_boolean().label("queued"),
                    case((Batch.kind.in_(tuple(LIFECYCLE_OPERATIONS)), Batch.payload["operation"])).label("operation"),
                    Project.status.label("project_status"), Project.voided_at.is_not(None).label("previously_voided"),
                    flags.c.has_voided, flags.c.has_deleted)
             .outerjoin(User, User.id == Batch.owner_id)
             .outerjoin(Project, Batch.project_id == Project.id).outerjoin(flags, flags.c.project_id == Batch.project_id)
             .where(scope).order_by(Batch.id.desc()))
    return [BatchSummary(id=row.id, batch_no=row.batch_no, folder_name=row.folder_name or row.batch_no,
                         owner_id=row.owner_id, owner_name=row.owner_name,
                         kind=row.kind, status=row.status, display_status=_display_status(row.kind, row.status, row.operation or {}),
                         asset_status=_asset_status(row.project_status, row.previously_voided, row.has_voided, row.has_deleted),
                         queued=bool(row.queued), updated_at=row.updated_at.replace(tzinfo=timezone.utc))
            for row in session.execute(query)]
