"""任务可以按来源和业务对象独立暂停。"""
from sqlalchemy import and_, func, not_, or_, select, true
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import Batch, BatchFile, Job


def admin_retryable(session: Session, job: Job) -> bool:
    """旧缩略图任务不能覆盖新版本或已补建的缓存。"""
    if job.status != "failed":
        return False
    if job.kind != "thumb":
        return job.kind in ("inspection", "backup")
    payload = job.payload if isinstance(job.payload, dict) else {}
    if not payload.get("batch_id") or not payload.get("batch_file_id"):
        return False
    batch = session.get(Batch, payload["batch_id"])
    file = session.get(BatchFile, payload["batch_file_id"])
    return bool(batch and file and file.batch_id == batch.id and not file.removed
                and file.upload_status == "done" and file.thumb_status == "failed"
                and batch.status not in ("已终止", "已撤回", "入库中", "入库异常", "已入库")
                and batch.payload.get("thumb_jobs", {}).get(str(file.id)) == job.id)


SIMPLE = {
    "remix_prompt": "catalog.remix",
    "thumb": "thumbnail.batch_generate",
    "ai_tag_batch": "ai.batch_tag",
    "catalog_thumb": "ops.thumbnail_rebuild",
    "embed_index": "ops.vector_rebuild",
    "field_index": "ops.vector_rebuild",
    "asset_recovery_apply": "recovery.apply",
}


def maintenance_feature(kind: str, *, scheduled: bool, source: str | None = None) -> str:
    suffix = "on_publication" if source == "publication" else "schedule" if scheduled else "manual"
    return f"ops.{kind}_{suffix}"


DELETION_FEATURES = ("postop.purge", "postop.void_project", "postop.void_item")


def deletion_keys(kind: str, params: dict) -> tuple[str, ...]:
    if kind == "purge":
        return ("postop.purge",)
    if kind == "void" and params.get("immediate_delete") is True:
        return ("postop.void_project" if params.get("project") else "postop.void_item", "postop.purge")
    return ()


def batch_deletion_keys(batch: Batch) -> tuple[str, ...]:
    return deletion_keys(batch.kind, batch.payload.get("operation", {}))


def deletion_batches(key: str) -> ColumnElement[bool]:
    immediate = and_(Batch.kind == "void", func.json_extract(Batch.payload, "$.operation.immediate_delete") == 1)
    if key == "postop.purge":
        return or_(Batch.kind == "purge", immediate)
    whole = func.coalesce(func.json_extract(Batch.payload, "$.operation.project"), 0)
    return and_(immediate, whole == int(key == "postop.void_project"))


def job_rules() -> dict[str, ColumnElement[bool]]:
    payload = Job.payload
    parent = aliased(Job)
    admitted = select(parent.id).where(parent.kind == "ai_tag_batch", parent.status.in_(("running", "done")),
        parent.payload["batch_id"].as_integer() == payload["batch_id"].as_integer(),
        parent.payload["run_id"].as_string() == payload["run_id"].as_string()).correlate(Job).exists()
    single = payload["single"].as_string().is_not(None)
    scheduled = payload["slot"].as_string().is_not(None)
    publication = func.coalesce(payload["source"].as_string(), "") == "publication"
    deletion_rules = {key: and_(Job.kind == "postop", select(Batch.id).where(
        Batch.id == payload["batch_id"].as_integer(), deletion_batches(key)).correlate(Job).exists())
        for key in DELETION_FEATURES}
    return {
        **{key: Job.kind == kind for kind, key in SIMPLE.items() if kind != "ai_tag_batch"},
        "ops.vector_rebuild": Job.kind.in_(("embed_index", "field_index")),
        "ai.batch_tag": or_(Job.kind == "ai_tag_batch", and_(Job.kind == "ai_tag_product", or_(single, not_(admitted)))),
        "ai.retry": and_(Job.kind == "ai_tag_product", single),
        **deletion_rules,
        "ops.inspection_schedule": and_(Job.kind == "inspection", scheduled),
        "ops.inspection_manual": and_(Job.kind == "inspection", not_(scheduled)),
        "ops.backup_schedule": and_(Job.kind == "backup", not_(publication), scheduled),
        "ops.backup_manual": and_(Job.kind == "backup", not_(publication), not_(scheduled)),
        "ops.backup_on_publication": and_(Job.kind == "backup", publication),
        "recovery.scan": and_(Job.kind == "asset_recovery", func.coalesce(payload["action"].as_string(), "") == "scan"),
        "recovery.stage": and_(Job.kind == "asset_recovery", func.coalesce(payload["action"].as_string(), "") == "stage"),
    }


def runnable(blocked: dict[str, str]) -> ColumnElement[bool]:
    if not blocked:
        return true()
    rules = job_rules()
    checkpoint = func.coalesce(Job.payload["waiting_feature"].as_string(), "")
    return and_(checkpoint.not_in(blocked), *(not_(rules[key]) for key in blocked.keys() & rules.keys()))


def job_features(session: Session, job: Job) -> tuple[str, ...]:
    payload = job.payload if isinstance(job.payload, dict) else {}
    if job.kind in SIMPLE:
        keys = [SIMPLE[job.kind]]
    elif job.kind == "ai_tag_product":
        if payload.get("single"):
            keys = ["ai.batch_tag", "ai.retry"]
        else:
            blocked_by_parent = session.scalar(select(job_rules()["ai.batch_tag"]).where(Job.id == job.id))
            keys = ["ai.batch_tag"] if blocked_by_parent else []
    elif job.kind == "postop":
        batch = session.get(Batch, payload["batch_id"]) if payload.get("batch_id") else None
        keys = list(batch_deletion_keys(batch)) if batch else []
    elif job.kind in ("backup", "inspection"):
        keys = [maintenance_feature(job.kind, scheduled=bool(payload.get("slot")), source=payload.get("source"))]
    elif job.kind == "asset_recovery" and payload.get("action") in ("stage", "scan"):
        keys = [f'recovery.{payload["action"]}']
    else:
        keys = []
    if payload.get("waiting_feature"):
        keys.append(payload["waiting_feature"])
    return tuple(keys)


def paused_ai_feature(session: Session, batch_id: int, blocked: dict[str, str]) -> str | None:
    affected = blocked.keys() & {"thumbnail.batch_generate", "ai.batch_tag", "ai.retry"}
    if not affected:
        return None
    rules = job_rules()
    paused = session.execute(select(*(rules[key].label(key) for key in affected)).where(
        Job.status == "queued", Job.kind.in_(("thumb", "ai_tag_batch", "ai_tag_product")),
        Job.payload["batch_id"].as_integer() == batch_id, or_(*(rules[key] for key in affected)),
    ).limit(1)).mappings().first()
    return next((blocked[key] for key in sorted(affected) if paused and paused[key]), None)
