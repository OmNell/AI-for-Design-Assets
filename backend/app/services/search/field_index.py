"""按字段存储与召回。只读取调用方授权的商品，缺失或失效字段不影响其他证据。"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import re

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import FieldIndex, FieldVector, Product, ProductFieldEmbedding as Link
from app.services.ai.field_catalog import FIXED_FIELDS
from app.services.ai.orchestrator import AiService
from app.services.ingest import vectors
from app.tag_values import concrete_value

LABELS = {"display_name": "商品名称", **FIXED_FIELDS, "category": "商品主体品类", "free_text": "商品描述"}
UNKNOWN = {"无", "未知", "不明", "不详", "无信息", "不确定", "暂无", "暂无信息", "无法识别",
           "未提供", "不适用", "未填写", "未标注", "其他", "null", "none", "n/a", "unknown"}
CONTACT = re.compile(r"(?i)(?:[\w.+-]+@[\w.-]+\.[a-z]+|(?<!\d)1[3-9]\d{9}(?!\d)|"
                     r"(?:账号|用户名|联系人|负责人|电话|手机号|地址|项目名称|口令)\s*[=:：]\s*\S+|"
                     r"(?<![\w])/(?:[^/\s]+/)+\S+)")
PAGE = 40


def field_text(key: str, value: str) -> str:
    return f"{LABELS[key]}：{value.strip()}"


def active_generation(session: Session, model: vectors.Model | None) -> int | None:
    if model is None:
        return None
    return session.scalar(select(FieldIndex.id).where(
        FieldIndex.model_generation == model.generation, FieldIndex.model_id == model.name,
        FieldIndex.model_version == model.version, FieldIndex.status == "formal"))


@dataclass(frozen=True)
class Fields:
    source_hash: str
    texts: dict[str, str]


def manifest_fields(ai: AiService, session: Session, data: dict, redactor,
                    ids: set[int] | None = None) -> dict[int, Fields]:
    private = vectors.private_terms(ai, session, data)
    raw = vectors._inputs(data, private)
    rows = {row["id"]: {"display_name": row["display_name"], "free_text": row["free_text"]}
            for row in data["products"] if ids is None or row["id"] in ids}
    for tag in data["tags"]:
        key, pid = tag["field_key"], tag["product_id"]
        if key in FIXED_FIELDS and tag["confirmation_status"] == "confirmed_value" and pid in rows:
            rows[pid][key] = tag["value"]
    terms = [*private, data["project"].get("project_name", "")]
    escapes = sorted(set(filter(None, terms)), key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, escapes)), re.I) if escapes else None
    result = {}
    for pid, values in rows.items():
        texts = {}
        for key, value in values.items():
            clean = CONTACT.sub(" ", redactor.clean(value))
            if pattern:
                clean = pattern.sub(" ", clean)
            clean = " ".join(concrete_value(clean.replace("[已省略]", " ")).split())
            if clean.casefold() in UNKNOWN or not re.search(r"\w", clean):
                continue
            texts[key] = field_text(key, clean)
        result[pid] = Fields(vectors.text_hash(raw[pid]), texts)
    return result


def data_rows(ai: AiService, session: Session, products: list[Product], redactor) -> dict[int, Fields]:
    from .indexes import product_manifests
    result = {}
    for data in product_manifests(session, products):
        result.update(manifest_fields(ai, session, data, redactor))
    return result


def valid(row: FieldVector, digest: str, index: FieldIndex) -> bool:
    if (row.state != "ready" or row.text_hash != digest or row.model_id != index.model_id
            or row.model_version != index.model_version or row.dimension != index.dimension
            or not row.embedding or len(row.embedding) != index.dimension * 4
            or row.checksum != hashlib.sha256(row.embedding).hexdigest()):
        return False
    vector = np.frombuffer(row.embedding, dtype="<f4")
    return bool(np.isfinite(vector).all() and np.any(vector))


def field_matches(session: Session, model: vectors.Model, dimension: int, digests: Mapping[int, str],
                  queries: Mapping[str, Sequence[float]]) -> tuple[dict[int, dict[str, float]], str]:
    generation = active_generation(session, model)
    if generation is None:
        return {}, "disabled"
    index = session.get(FieldIndex, generation)
    if index.dimension != dimension:
        return {}, "partial"
    normalized = {}
    partial = False
    for key, query in queries.items():
        if key not in LABELS:
            continue
        vec = np.asarray(query, dtype=np.float64)
        if vec.shape != (dimension,) or not np.isfinite(vec).all() or not np.any(vec):
            partial = True
            continue
        normalized[key] = vec / np.linalg.norm(vec)
    if not normalized:
        return {}, "partial" if partial else "ready"
    scores: dict[int, dict[str, float]] = defaultdict(dict)
    ids = list(digests)
    for offset in range(0, len(ids), PAGE):
        batch = ids[offset:offset + PAGE]
        links = list(session.scalars(select(Link).where(Link.generation == generation, Link.product_id.in_(batch))))
        partial |= len({link.product_id for link in links}) < len(batch)
        wanted = [link for link in links if link.field_key in normalized]
        by_id = {row.id: row for row in session.scalars(select(FieldVector).where(
            FieldVector.id.in_({link.vector_id for link in wanted})))}
        # 同页共享同一文本的商品只做一次余弦计算。
        memo: dict[tuple[str, int], float] = {}
        for link in wanted:
            row = by_id.get(link.vector_id)
            if (link.source_hash != digests[link.product_id] or row is None
                    or not valid(row, link.text_hash, index)):
                partial = True
                continue
            pair = link.field_key, row.id
            if pair not in memo:
                vector = np.frombuffer(row.embedding, dtype="<f4").astype(np.float64)
                cosine = float(np.dot(normalized[link.field_key], vector) / np.linalg.norm(vector))
                memo[pair] = round(min(1.0, max(-1.0, cosine)), 6)
            scores[link.product_id][link.field_key] = memo[pair]
    return dict(scores), "partial" if partial else "ready"
