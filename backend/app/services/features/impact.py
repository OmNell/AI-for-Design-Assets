"""管理员查看当前任务和批次在各能力上的受理状态。"""
from collections import Counter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Batch, Job

from . import BUSINESS, operation_keys
from .jobs import job_features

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
            if batch.kind == "purge":
                keys.add("postop.purge")
        if batch.kind != "ingest" and batch.status in ("已暂存", "待核对", "已驳回"):
            keys.update(operation_keys(batch.kind, batch.payload.get("operation", {})))
        batches.update(keys)
    return waiting, running, batches
