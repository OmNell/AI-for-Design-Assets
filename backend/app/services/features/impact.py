"""管理员查看当前任务和批次在各能力上的受理状态。"""
from collections import Counter
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.db.models import BackupRecord, Batch, ExpectedDeletion, Job, PostopPlan, ReviewSnapshot

from . import BUSINESS, operation_keys
from .jobs import batch_deletion_keys, deletion_batches, job_features, job_rules

BACKUP_TASK_KEYS = {"ops.backup_schedule", "ops.backup_manual", "ops.backup_on_publication"}

BATCH_STATES = {
    "已暂存": (BUSINESS, "ai.pre_description", "ai.batch_tag"),
    "AI 处理中": ("ai.batch_tag", "ai.retry"),
    "AI 处理失败": ("ai.retry",),
    "待核对": (BUSINESS, "review.edit", "review.bulk_edit", "review.relations", "review.append_image",
              "review.remove_image", "review.submit", "ops.owner_change"),
    "待初审": (BUSINESS, "audit.first"),
    "待终审": (BUSINESS, "audit.final"),
}
BATCH_STATES["已驳回"] = BATCH_STATES["待核对"]


def impact_counts(session: Session) -> tuple[Counter, Counter, Counter]:
    waiting, running, batches = Counter(), Counter(), Counter()
    for job in session.scalars(select(Job).where(Job.status.in_(("queued", "running", "paused")))):
        (running if job.status == "running" else waiting).update(set(job_features(session, job)))
    for batch in session.scalars(select(Batch).where(Batch.status.in_(BATCH_STATES.keys()))):
        keys = set(BATCH_STATES[batch.status])
        if batch.status == "待终审":
            if batch.kind in ("ingest", "rename", "move", "restore"):
                keys.add("audit.destination_edit")
            if batch.kind == "ingest":
                keys.add("ingest.publish")
            keys.update(batch_deletion_keys(batch))
        if batch.kind != "ingest" and batch.status in ("已暂存", "待核对", "已驳回"):
            keys.update(operation_keys(batch.kind, batch.payload.get("operation", {})))
        batches.update(keys)
    return waiting, running, batches


def deletion_scope(session: Session, key: str) -> list[dict]:
    completed = (select(ExpectedDeletion.batch_id, func.count().label("files"))
                 .where(ExpectedDeletion.completed_at.is_not(None))
                 .group_by(ExpectedDeletion.batch_id).subquery())
    total = func.coalesce(func.json_array_length(PostopPlan.purge),
        case((ReviewSnapshot.id.is_not(None),
              func.json_array_length(ReviewSnapshot.content, "$.operation.purge.files"))))
    query = (select(Batch.batch_no, Batch.status, total, func.coalesce(completed.c.files, 0))
        .outerjoin(PostopPlan, PostopPlan.batch_id == Batch.id)
        .outerjoin(ReviewSnapshot, and_(ReviewSnapshot.batch_id == Batch.id, ReviewSnapshot.round == Batch.round,
            ReviewSnapshot.digest == Batch.review_snapshot_hash, Batch.status.in_(("待初审", "待终审"))))
        .outerjoin(completed, completed.c.batch_id == Batch.id)
        .where(deletion_batches(key), Batch.lock_active.is_(True)).order_by(Batch.id))
    return [{"batch_no": number, "status": status, "completed_files": done,
             "remaining_files": max(0, files - done) if files is not None else None}
            for number, status, files, done in session.execute(query)]


def backup_task_scope(session: Session, key: str) -> dict:
    query = (select(Job.status, func.count(Job.id), func.max(BackupRecord.verified_at))
        .outerjoin(BackupRecord).where(job_rules()[key]).group_by(Job.status))
    counts = {status: (count, verified) for status, count, verified in session.execute(query)}
    completed, last_success = counts.get("done", (0, None))
    return {"completed": completed, "last_success_at": last_success,
            "running": counts.get("running", (0, None))[0],
            "waiting": sum(counts.get(state, (0, None))[0] for state in ("queued", "paused"))}
