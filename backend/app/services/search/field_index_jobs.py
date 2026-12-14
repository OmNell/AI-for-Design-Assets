"""分批构建、审计和切换字段索引。联网不持有数据库事务，候选不改变正式检索。"""
from __future__ import annotations

from collections.abc import Iterator
import hashlib
from pathlib import Path
import struct
import threading
import time

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import FieldIndex, FieldVector, Job, Product, ProductEmbedding, ProductFieldEmbedding as Link
from app.errors import AppError
from app.services.ai.client import AiCallError, collect_embedding_usage
from app.services.ai.orchestrator import AiService
from app.services.ai.settings import require_admin
from app.services.auth.service import LoginContext
from app.services.ingest import vectors
from app.services.jobs import JobContext, JobFailure
from app.services.oplog import OplogService
from app.services.upload.service import UploadService
from .field_index import PAGE, Fields, active_generation, data_rows, manifest_fields, valid
from .indexes import active_products

FIELD_JOB = "field_index"
# 后台构建与在线发布共用一个请求通道，避免同时为同一内容付费。
_CALL_LOCK = threading.Lock()
_next_request = 0.0


class BuildFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requests_per_second: int = Field(default=4, ge=1, le=20, strict=True)


class Progress(BaseModel):
    generation: int
    status: str
    paused: bool
    requests_per_second: int
    calls: int
    input_tokens: int
    products: int = 0
    products_ready: int = 0
    total: int = 0
    ready: int = 0
    failures: int = 0
    error: str | None = None
    running: bool = False
    verified: bool = False
    estimated_calls: int = 0
    estimated_input_tokens: int = 0


class FieldStatus(BaseModel):
    model_id: str
    model_generation: int
    dimension: int
    products: int
    fields: int
    estimated_calls: int
    estimated_input_tokens: int
    indexes: list[Progress]


def _redactor(ai: AiService, session: Session):
    from . import SearchService
    from app.db.models import User
    from . import Redactor

    redactor = SearchService(ai, None, None)._redactor(session)
    names = Redactor([name for name in session.scalars(select(User.display_name)) if name])

    class Cleaner:
        @staticmethod
        def clean(value: str) -> str:
            return names.clean(redactor.clean(value))

    return Cleaner()


def _new(model: vectors.Model, dimension: int, rate: int) -> FieldIndex:
    return FieldIndex(model_id=model.name, model_version=model.version, model_generation=model.generation,
                      dimension=dimension, requests_per_second=rate, status="candidate")


def _current(session: Session, ai: AiService, index: FieldIndex) -> vectors.Model | None:
    model = vectors.formal_model(ai, session)
    if (model and model.generation == index.model_generation and model.name == index.model_id
            and model.version == index.model_version and vectors.dimension_for(session, model) == index.dimension):
        return model
    return None


def _jobs(generation: int):
    return select(Job).where(Job.kind == FIELD_JOB, Job.payload["generation"].as_integer() == generation)


def _schedule(ai: AiService, session: Session, index: FieldIndex) -> None:
    if not index.paused and not session.scalar(_jobs(index.id).where(Job.status == "queued").limit(1)):
        ai.queue.enqueue(FIELD_JOB, {"generation": index.id}, session=session)


def _cache(session: Session, index: FieldIndex, hashes: set[str]) -> dict[str, FieldVector]:
    if not hashes:
        return {}
    return {row.text_hash: row for row in session.scalars(select(FieldVector).where(
        FieldVector.model_id == index.model_id, FieldVector.model_version == index.model_version,
        FieldVector.dimension == index.dimension, FieldVector.text_hash.in_(hashes)))}


def _texts(rows: dict[int, Fields]) -> dict[str, str]:
    return {vectors.text_hash(text): text for entry in rows.values() for text in entry.texts.values()}


def _link(session: Session, index: FieldIndex, rows: dict[int, Fields], ids: set[int]) -> None:
    """只改动影响到的字段。旧资料不可用时，同一事务移除其映射。"""
    saved = _cache(session, index, set(_texts(rows)))
    prior = {(r.product_id, r.field_key): r for r in session.scalars(select(Link).where(
        Link.generation == index.id, Link.product_id.in_(ids)))}
    for pid, entry in rows.items():
        for key, text in entry.texts.items():
            digest = vectors.text_hash(text)
            vector = saved.get(digest)
            if vector is None:
                continue
            row = prior.pop((pid, key), None)
            if row is None:
                row = Link(generation=index.id, product_id=pid, field_key=key)
                session.add(row)
            row.source_hash, row.text_hash, row.vector_id = entry.source_hash, digest, vector.id
    for stale in prior.values():
        session.delete(stale)


def _progress(session: Session, index: FieldIndex) -> Progress:
    running = session.scalar(_jobs(index.id).where(Job.status.in_(("queued", "running"))).limit(1))
    return Progress(generation=index.id, status=index.status, paused=index.paused, calls=index.calls,
                    input_tokens=index.input_tokens, requests_per_second=index.requests_per_second,
                    running=running is not None)


def _batch(session: Session, ai: AiService, cursor: int, redactor) -> dict[int, Fields]:
    products = list(session.scalars(active_products().where(Product.id > cursor).order_by(Product.id).limit(PAGE)))
    return data_rows(ai, session, products, redactor)


def _scan(session: Session, ai: AiService) -> FieldStatus:
    """只读预估和切换门禁共用同一套覆盖校验；批次间只保留去重后的摘要。"""
    model = vectors.formal_model(ai, session)
    dim = vectors.dimension_for(session, model) if model else None
    if not model or not dim:
        raise AppError("formal_index_missing", "请先建立正式综合向量索引", 409)
    target = _new(model, dim, 1)
    indexes = list(session.scalars(select(FieldIndex).where(
        FieldIndex.model_generation == model.generation, FieldIndex.status != "archived").order_by(FieldIndex.id)))
    reports = [_progress(session, index) for index in indexes]
    result = FieldStatus(model_id=model.name, model_generation=model.generation, dimension=dim,
                         products=0, fields=0, estimated_calls=0, estimated_input_tokens=0, indexes=reports)
    redactor = _redactor(ai, session)
    missing: set[str] = set()
    cursor = 0
    while rows := _batch(session, ai, cursor, redactor):
        cursor = max(rows)
        result.products += len(rows)
        result.fields += sum(len(entry.texts) for entry in rows.values())
        texts = _texts(rows)
        cache = _cache(session, target, set(texts))
        good = {key for key, value in cache.items() if valid(value, key, target)}
        for digest in set(texts) - good - missing:
            missing.add(digest)
            # 按脱敏文本字符数保守预估，用量以实际模型账单为准。
            result.estimated_input_tokens += len(texts[digest])
        if not indexes:
            continue
        integrated = {r.product_id: r for r in session.scalars(select(ProductEmbedding).where(
            ProductEmbedding.product_id.in_(rows), ProductEmbedding.model_id == model.name,
            ProductEmbedding.model_version == model.version, ProductEmbedding.index_generation == model.generation))}
        for index, report in zip(indexes, reports):
            links = {(r.product_id, r.field_key): r for r in session.scalars(select(Link).where(
                Link.generation == index.id, Link.product_id.in_(rows)))}
            for pid, entry in rows.items():
                complete = vectors._valid(integrated.get(pid), entry.source_hash, dim)
                if not complete:
                    report.error = "综合向量缺失或资料已变化，请先补齐综合索引"
                for key, text in entry.texts.items():
                    digest = vectors.text_hash(text)
                    row, link = cache.get(digest), links.get((pid, key))
                    if (link and digest in good and link.vector_id == row.id and link.text_hash == digest
                            and link.source_hash == entry.source_hash):
                        report.ready += 1
                    else:
                        complete = False
                        if row and row.state == "failed":
                            report.failures += 1
                            report.error = row.error
                report.products_ready += int(complete)
    result.estimated_calls = len(missing)
    for index, report in zip(indexes, reports):
        report.products = result.products
        report.total = result.fields
        report.estimated_calls = result.estimated_calls
        report.estimated_input_tokens = result.estimated_input_tokens
        stored = session.scalar(select(func.count()).select_from(Link).where(Link.generation == index.id))
        report.verified = bool(result.products and report.products_ready == result.products
                               and stored == result.fields == report.ready and _current(session, ai, index))
        if not report.verified and not report.running and not report.error:
            report.error = "商品或字段尚未全部校验，请继续构建"
    return result


def _persist(session: Session, index: FieldIndex, digest: str, blob: bytes | None, error: str | None,
             usage: list[dict]) -> None:
    row = _cache(session, index, {digest}).get(digest)
    if not row:
        row = FieldVector(model_id=index.model_id, model_version=index.model_version,
                          dimension=index.dimension, text_hash=digest)
        session.add(row)
    row.state = "ready" if blob else "failed"
    row.error, row.embedding = error, blob
    row.checksum = hashlib.sha256(blob).hexdigest() if blob else None
    index.calls += len(usage)
    index.input_tokens += sum(int(call["input_tokens"]) for call in usage)


def _generate(ai: AiService, index: FieldIndex, rows: dict[int, Fields], attempted: set[str],
              batch_id: int | None = None, *, online: bool = False, max_calls: int | None = None) -> bool:
    global _next_request
    db = ai.auth.database
    texts = _texts(rows)
    with db.session() as session:
        cache = _cache(session, index, set(texts))
        pending = [k for k in texts if k not in attempted and (k not in cache or not valid(cache[k], k, index))]
    for digest in pending:
        with _CALL_LOCK:
            time.sleep(max(0, _next_request - time.monotonic()))
            with db.session() as session:
                fresh = session.get(FieldIndex, index.id)
                model = _current(session, ai, fresh)
                if not model or fresh.paused or fresh.status == "archived":
                    return False
                if online and "ops.vector_rebuild" in ai.auth.features.unavailable(session):
                    return False
                ai.auth.features.checkpoint(session, "ops.vector_rebuild")
                saved = _cache(session, fresh, {digest}).get(digest)
                if saved and valid(saved, digest, fresh):
                    continue
                if max_calls is not None and len(attempted) >= max_calls:
                    raise JobFailure("已达到隔离测试调用上限", retryable=False)
            attempted.add(digest)
            error = blob = None
            with collect_embedding_usage() as usage:
                try:
                    client = vectors.client_for(ai, model)
                    _next_request = time.monotonic() + 1.0 / index.requests_per_second
                    value = client.embed(texts[digest], batch_id)
                    vectors.validate_vector(value, index.dimension)
                    blob = struct.pack(f"<{len(value)}f", *value)
                except JobFailure:
                    error = "向量模型身份与配置不一致"
                except (AiCallError, OverflowError, struct.error):
                    error = "向量服务调用失败或返回维度不一致"
            with db.session() as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                _persist(session, session.get(FieldIndex, index.id), digest, blob, error, usage)
    return True


def _build(ai: AiService, generation: int, *, max_calls: int | None = None) -> None:
    db = ai.auth.database
    with db.session() as session:
        redactor = _redactor(ai, session)
    cursor = 0
    attempted: set[str] = set()
    while True:
        with db.session() as session:
            index = session.get(FieldIndex, generation)
            if not index or index.paused or index.status == "archived" or not _current(session, ai, index):
                return
            rows = _batch(session, ai, cursor, redactor)
        if not rows:
            break
        cursor = max(rows)
        if not _generate(ai, index, rows, attempted, max_calls=max_calls):
            return
        with db.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            current = session.get(FieldIndex, generation)
            if current.paused or current.status == "archived" or not _current(session, ai, current):
                return
            products = list(session.scalars(active_products().where(Product.id.in_(rows))))
            # 调用期间的编辑、作废、删除均以当前资料为准。
            _link(session, current, data_rows(ai, session, products, redactor), set(rows))
    with db.session() as session:
        current = session.get(FieldIndex, generation)
        if current.paused or current.status == "archived" or not _current(session, ai, current):
            return
        active = active_products().with_only_columns(Product.id)
        session.execute(delete(Link).where(Link.generation == generation, Link.product_id.not_in(active))
                        .execution_options(synchronize_session=False))
    with db.session() as session:
        info = next((r for r in _scan(session, ai).indexes if r.generation == generation), None)
        if info and not info.verified and not info.paused:
            raise JobFailure(info.error or "商品或字段完整性校验未通过", retryable=False)


def _activate(session: Session, ai: AiService, index: FieldIndex) -> None:
    info = next((r for r in _scan(session, ai).indexes if r.generation == index.id), None)
    if not info or not info.verified or info.running or info.paused:
        raise AppError("field_index_incomplete", "字段未完全覆盖、任务尚未结束或模型不一致，暂不可切换", 409)
    model = _current(session, ai, index)
    config = ai.settings._effective(session).model_copy(update={"model_embed": model.name, "model_embed_version": model.revision})
    if vectors._model_identity(config, ai.auth.config.ai_mode == "dev") != (model.name, model.version):
        raise AppError("index_provider_changed", "向量服务配置已变化，无法使用该索引", 409)
    for other in session.scalars(select(FieldIndex).where(
            FieldIndex.model_generation == index.model_generation, FieldIndex.id != index.id,
            FieldIndex.status.in_(("formal", "rollback")))):
        other.status = "rollback" if other.status == "formal" else "archived"
    session.flush()
    index.status = "formal"


def build_isolated(ai: AiService, *, isolated_dir: Path, max_calls: int = 300,
                   requests_per_second: int = 8) -> dict:
    """离线验收入口。只读 NAS 的隔离副本中执行，不启动其他作业。"""
    db = ai.auth.database
    target = isolated_dir.resolve(strict=True)
    if (not ai.auth.config.recovery.read_only or target != db.data_dir.resolve(strict=True)
            or not any(part.startswith("search-v21.") for part in target.parts)
            or (target / "app.db").resolve(strict=True).parent != target or (target / "app.db").stat().st_nlink != 1):
        raise ValueError("只允许在独立的只读 NAS 搜索验证副本中运行")
    options = BuildFields(requests_per_second=requests_per_second)
    with db.session() as session:
        status = _scan(session, ai)
        if status.estimated_calls > max_calls:
            raise ValueError(f"去重后预计需要 {status.estimated_calls} 次调用，超过隔离测试预算")
        model = vectors.formal_model(ai, session)
        index = session.scalar(select(FieldIndex).where(
            FieldIndex.model_generation == model.generation, FieldIndex.status == "candidate"))
        if not index:
            index = _new(model, status.dimension, options.requests_per_second)
            session.add(index)
            session.flush()
        index.paused = False
    _build(ai, index.id, max_calls=max_calls)
    with db.session() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        _activate(session, ai, session.get(FieldIndex, index.id))
        OplogService(session).write(None, "system", "隔离验证字段索引", "embedding_index", str(index.id), None,
                                    {"generation": index.id}, "成功", "离线验证")
        return _scan(session, ai).model_dump()


def prepare_fields(ai: AiService, model: vectors.Model, data: dict, ids: set[int], batch_id: int | None) -> None:
    """仅在管理员已启用字段检索后预生成，未公开资料不写商品映射。"""
    if not ids:
        return
    with ai.auth.database.session() as session:
        generation = active_generation(session, model)
        if generation is None:
            return
        index = session.get(FieldIndex, generation)
        rows = manifest_fields(ai, session, data, _redactor(ai, session), ids)
    attempted: set[str] = set()
    keys = list(rows)
    for offset in range(0, len(keys), PAGE):
        group = {pid: rows[pid] for pid in keys[offset:offset + PAGE]}
        if not _generate(ai, index, group, attempted, batch_id, online=True):
            break


def publish_fields(ai: AiService, session: Session, model: vectors.Model, data: dict, ids: set[int]) -> None:
    indexes = list(session.scalars(select(FieldIndex).where(
        FieldIndex.model_generation == model.generation, FieldIndex.model_version == model.version,
        FieldIndex.status.in_(("formal", "candidate", "rollback")))))
    if not indexes:
        return
    rows = manifest_fields(ai, session, data, _redactor(ai, session), ids)
    keys = [row["id"] for row in data["products"]]
    for index in indexes:
        missing = False
        for offset in range(0, len(keys), PAGE):
            group = set(keys[offset:offset + PAGE])
            selected = {pid: rows[pid] for pid in group if pid in rows}
            _link(session, index, selected, group)
            hashes = set(_texts(selected))
            missing |= len(_cache(session, index, hashes)) != len(hashes)
        # 管理员在发布过程中换代，或仅有候选索引时，由原队列补齐缺失部分。
        if missing and not index.paused:
            _schedule(ai, session, index)


def retire_fields(session: Session, old_model: vectors.Model) -> None:
    """综合模型变更后，旧字段代次须重新核验，不能跨模型沿用。"""
    for row in session.scalars(select(FieldIndex).where(
            FieldIndex.model_generation == old_model.generation, FieldIndex.status != "archived")):
        if row.status == "formal":
            row.status = "rollback"
        elif row.status == "candidate":
            row.paused = True
        else:
            row.status = "archived"


class FieldIndexService:
    def __init__(self, ai: AiService) -> None:
        self.ai, self.auth = ai, ai.auth

    def handle(self, context: JobContext) -> None:
        _build(self.ai, context.job.payload["generation"])

    @staticmethod
    def _admin(session: Session, login: LoginContext) -> None:
        UploadService._check_login(session, login)
        require_admin(session, login.user)

    def read(self, login: LoginContext) -> FieldStatus:
        with self.auth.database.session() as session:
            self._admin(session, login)
            return _scan(session, self.ai)

    def build(self, data: BuildFields, login: LoginContext, host: str) -> FieldStatus:
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            self._admin(session, login)
            self.auth.features.require(session, "ops.vector_rebuild")
            model = vectors.formal_model(self.ai, session)
            dim = vectors.dimension_for(session, model) if model else None
            if not model or not dim:
                raise AppError("formal_index_missing", "请先建立正式综合向量索引", 409)
            if session.scalar(select(FieldIndex.id).where(
                    FieldIndex.model_generation == model.generation, FieldIndex.status == "candidate")):
                raise AppError("field_candidate_exists", "已有候选字段索引，请继续或取消原任务", 409)
            index = _new(model, dim, data.requests_per_second)
            session.add(index)
            session.flush()
            _schedule(self.ai, session, index)
            OplogService(session).write(login.user.id, "admin", "建立候选字段索引", "embedding_index",
                str(index.id), None, data.model_dump(), "成功", host)
        return self.read(login)

    def action(self, generation: int, action: str, login: LoginContext, host: str) -> FieldStatus:
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            self._admin(session, login)
            index = session.get(FieldIndex, generation)
            if not index or index.status == "archived" or not _current(session, self.ai, index):
                raise AppError("field_index_missing", "字段索引不存在或已切换综合模型", 404)
            if action in ("switch", "rollback", "disable"):
                self.auth.features.require(session, "ops.vector_switch")
            if action in ("resume", "retry"):
                self.auth.features.require(session, "ops.vector_rebuild")
            before = {"status": index.status, "paused": index.paused}
            if (action, index.status) in (("switch", "candidate"), ("rollback", "rollback")):
                _activate(session, self.ai, index)
            elif action == "disable" and index.status == "formal":
                for previous in session.scalars(select(FieldIndex).where(
                        FieldIndex.model_generation == index.model_generation, FieldIndex.status == "rollback")):
                    previous.status = "archived"
                index.status = "rollback"
            elif action == "pause" and not index.paused:
                index.paused = True
            elif (action == "resume" and index.paused) or (action == "retry" and not index.paused):
                if action == "retry" and _progress(session, index).running:
                    raise AppError("field_index_running", "当前构建任务尚未结束", 409)
                index.paused = False
                _schedule(self.ai, session, index)
            elif action == "cancel" and index.status == "candidate":
                index.status = "archived"
            else:
                raise AppError("field_index_action", "当前字段索引状态不支持该操作", 409)
            labels = {"switch": "启用", "disable": "停用", "rollback": "回滚", "pause": "暂停",
                      "resume": "继续", "retry": "补齐", "cancel": "取消"}
            OplogService(session).write(login.user.id, "admin", labels[action] + "字段索引", "embedding_index",
                str(index.id), before, {"status": index.status, "paused": index.paused}, "成功", host)
        return self.read(login)
